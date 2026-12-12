import gzip
import subprocess

import pytest

from subllm.code_context import CodeContext, encode, extract_context, pages, safe_path, select_code_context
from subllm.dsl_edit import apply_edits, editing_records
from subllm.errors import CompletionError


def test_compressed_extraction_preserves_all_canonical_evidence(tmp_path, monkeypatch):
    from subllm import code_context_extraction as module

    record = context_record()
    record['metadata']['generation'] = {'evidence': 'repeated evidence ' * 1000}
    envelope = {'records': [record, record], 'warnings': ['canonical warning']}
    payload = encode(envelope).encode()
    output = tmp_path / 'records.json.gz'
    output.write_bytes(gzip.compress(payload))
    monkeypatch.setattr(module, 'MAX_DSL_BYTES', output.stat().st_size)
    monkeypatch.setattr(module, 'MAX_EXPANDED_DSL_BYTES', len(payload))
    assert len(payload) > module.MAX_DSL_BYTES
    assert module.read_extraction(output) == envelope



def test_unprojected_core_extraction_still_exceeds_expansion_budget(tmp_path):
    from subllm import code_context as module

    # Match the measured Core envelope size without storing repository source.
    payload_bytes = 91_940_009
    prefix, suffix = b'{"records":[],"warnings":["', b'"]}'
    output = tmp_path / 'records.json.gz'
    with gzip.open(output, 'wb') as stream:
        stream.write(prefix)
        remaining = payload_bytes - len(prefix) - len(suffix)
        chunk = b'x' * (1024 * 1024)
        while remaining:
            count = min(remaining, len(chunk))
            stream.write(chunk[:count])
            remaining -= count
        stream.write(suffix)
    with pytest.raises(CompletionError, match='expanded output exceeds extraction budget'):
        module.read_extraction(output)

def test_compressed_transport_budget_is_checked_before_decompression(tmp_path, monkeypatch):
    from subllm import code_context_extraction as module

    output = tmp_path / 'records.json.gz'
    output.write_bytes(b'not gzip')
    monkeypatch.setattr(module, 'MAX_DSL_BYTES', 7)
    with pytest.raises(CompletionError, match='output exceeds extraction budget'):
        module.read_extraction(output)


@pytest.mark.parametrize('members', [1, 2])
def test_expansion_budget_rejects_compressed_bombs_and_concatenated_members(tmp_path, monkeypatch, members):
    from subllm import code_context_extraction as module

    output = tmp_path / 'records.json.gz'
    output.write_bytes(gzip.compress(b'x' * 1024) * members)
    monkeypatch.setattr(module, 'MAX_EXPANDED_DSL_BYTES', 1024 * members - 1)
    with pytest.raises(CompletionError, match='expanded output exceeds extraction budget'):
        module.read_extraction(output)


@pytest.mark.parametrize(
    'payload',
    [b'not gzip', gzip.compress(b'{}', mtime=0)[:-1], gzip.compress(b'{}', mtime=0) + b'invalid'],
    ids=['plain-bytes', 'truncated-gzip', 'trailing-bytes'],
)
def test_invalid_or_truncated_extraction_fails_closed(tmp_path, payload):
    from subllm.code_context import read_extraction

    output = tmp_path / 'records.json.gz'
    output.write_bytes(payload)
    with pytest.raises(CompletionError, match='compressed extraction is invalid'):
        read_extraction(output)


def context_record(name='src/auth.py', identity='auth', body='def allow(user):\n    return True\n'):
    return {
        'schemaVersion': 't2c.intent/v1', 'id': identity,
        'statement': {'kind': 'python_symbol_fact', 'action': 'declare', 'object': 'allow', 'text': 'declare allow'},
        'source': {'path': name, 'lines': {'start': 1, 'end': len(body.splitlines())},
                   'symbol': 'allow', 'extractor': 't2c/python-ast@5', 'rawExcerpt': body.rstrip('\n')},
        'epistemic': {'class': 'fact'}, 'metadata': {'arguments': ['user']},
    }


def fixture_context(root):
    source = b'def allow(user):\n    return True\n'
    file = root / 'src/auth.py'
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(source)
    context = CodeContext([context_record()], {'src/auth.py': source}, {'source_sha': 'a' * 40})
    return context, file


def test_prose_tests_and_docs_select_only_model_chosen_record():
    records = [context_record()]
    sources = {'src/auth.py': b'def allow(user):\n    return True\n'}
    for i in range(80):
        name = f'tests/unrelated_{i}.py'
        body = '# Unrelated large file\n' * 4000
        records.append(context_record(name, f'other-{i}', body))
        sources[name] = body.encode()
    context = CodeContext(records, sources, {})
    seen = []

    def query(function, instruction, payload):
        seen.extend(r['id'] for r in payload['records'])
        assert 'rawExcerpt' not in encode(payload)
        assert 'Unrelated large file' not in encode(payload)
        return {'ids': ['auth'] if any(r['id'] == 'auth' for r in payload['records']) else []}

    selected = select_code_context(context, 'Fix authentication; update tests and docs, uruchom testów.', query)
    assert [r['id'] for r in selected] == ['auth']
    assert set(seen) == {r['id'] for r in records}
    assert sum(map(len, sources.values())) > 262144


@pytest.mark.parametrize('answer', [{'ids': ['../private.py']}, {'ids': ['auth', 'auth']},
                                   {'ids': ['auth'], 'shell': 'touch evil'}, {'ids': 'auth'}])
def test_model_cannot_invent_selection(tmp_path, answer):
    context, _ = fixture_context(tmp_path)
    with pytest.raises(CompletionError, match='invalid record IDs'):
        select_code_context(context, 'repair', lambda *args: answer)


def test_every_page_is_queried_and_reduction_is_model_driven():
    records = [context_record(identity=f'node-{i}') for i in range(60)]
    context = CodeContext(records, {'src/auth.py': b'def allow(user):\n    return True\n'}, {})
    calls = []

    def query(function, instruction, payload):
        calls.append(instruction)
        ids = [r['id'] for r in payload['records']]
        return {'ids': ids[:4 if 'reduction pass' in instruction else 32]}

    # Enough nodes to force multi-page selection and a semantic reduction.
    for r in records:
        r['statement']['text'] = 'semantic description ' * 80
    chosen = select_code_context(context, 'repair', query)
    assert len(chosen) <= 32
    assert any('reduction pass' in c for c in calls)


def test_page_byte_budget_uses_utf8_and_has_no_silent_truncation():
    records = [{'id': str(i), 'text': 'ą' * 30} for i in range(3)]
    result = pages(records, budget=100)
    assert [r for p in result for r in p] == records
    assert all(len(encode(p).encode()) <= 100 for p in result)
    with pytest.raises(CompletionError, match='single record'):
        pages([{'text': 'x' * 100}], budget=100)


def test_source_boundary_excludes_secret_paths_symlinks_and_traversal(tmp_path):
    for name in ['../auth.py', '.env.py', 'vendor/auth.py', '/tmp/auth.py', 'x/../../auth.py', 'a\\b.py']:
        with pytest.raises(CompletionError):
            safe_path(tmp_path, name)
    (tmp_path / 'linked').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(CompletionError, match='symlink'):
        safe_path(tmp_path, 'linked/auth.py')


def edit_for(record, replacement='def allow(user):\n    return user is not None\n'):
    return {'edits': [{'id': record['id'], 'file_sha256': record['file_sha256'], 'replacement': replacement}],
            'summary': 'Reject missing identity'}


def test_applies_only_exact_node_and_preserves_unrelated_source(tmp_path):
    context, file = fixture_context(tmp_path)
    file.write_bytes(file.read_bytes() + b'\nUNCHANGED = 42\n')
    context.sources['src/auth.py'] = file.read_bytes()
    selected = editing_records(context, [context.projection(context.records[0])])
    receipts = apply_edits(tmp_path, context, selected, edit_for(selected[0]))
    assert file.read_text() == 'def allow(user):\n    return user is not None\n\nUNCHANGED = 42\n'
    assert receipts[0]['before_sha256'] != receipts[0]['after_sha256']


@pytest.mark.parametrize('failure', ['stale', 'digest', 'unknown', 'overlap', 'syntax', 'truncated'])
def test_rejects_unsafe_edits_without_writing(tmp_path, failure):
    context, file = fixture_context(tmp_path)
    if failure == 'truncated':
        context.records[0]['source']['rawExcerpt'] = 'def allow(user):'
    selected = editing_records(context, [context.projection(context.records[0])])
    answer = edit_for(selected[0])
    if failure == 'stale':
        file.write_text('changed by another writer\n')
    elif failure == 'digest':
        answer['edits'][0]['file_sha256'] = '0' * 64
    elif failure == 'unknown':
        answer['edits'][0]['id'] = 'outside'
    elif failure == 'overlap':
        answer['edits'].append(answer['edits'][0])
    elif failure == 'syntax':
        answer['edits'][0]['replacement'] = 'def invalid(\n'
    before = file.read_bytes()
    with pytest.raises(CompletionError):
        apply_edits(tmp_path, context, selected, answer)
    assert file.read_bytes() == before


def test_missing_runtime_does_not_fall_back_to_source(tmp_path):
    with pytest.raises(CompletionError, match='independent build'):
        extract_context(tmp_path, {})






def test_runtime_pin_mismatch_is_rejected_before_extraction(tmp_path, monkeypatch):
    from subllm import code_context_extraction

    monkeypatch.setattr(code_context_extraction.subprocess, 'run',
                        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, b'b' * 40))
    with pytest.raises(CompletionError, match='pin mismatch'):
        extract_context(tmp_path, {'SUBLLM_CODE2DSL_RUNTIME': str(tmp_path),
                                  'SUBLLM_CODE2DSL_SHA': 'a' * 40,
                                  'SUBLLM_CODE2DSL_BUILD_SHA256': '0' * 64})


def test_identical_canonical_facts_coalesce_but_conflicting_ids_fail():
    import copy

    from subllm.code_context import unique_records
    record = context_record()
    assert unique_records([record, copy.deepcopy(record)]) == [record]
    conflict = copy.deepcopy(record)
    conflict['source']['rawExcerpt'] = 'different source'
    with pytest.raises(CompletionError, match='conflicting source identity'):
        unique_records([record, conflict])


def test_large_inventory_uses_llm_file_selection_before_details():
    from subllm.code_context import file_inventory
    records = []
    sources = {}
    for i in range(100):
        name = f'docs/file-{i}.py'
        sources[name] = b'def allow(user):\n    return True\n'
        r = context_record(name, f'node-{i}')
        r['metadata']['detail'] = 'unrelated internal fact ' * 200
        records.append(r)
    context = CodeContext(records, sources, {})
    assert len(file_inventory(context)) == 100
    stages = []

    def query(function, instruction, payload):
        inventory = 'file inventory stage' in instruction
        stages.append(inventory)
        if inventory:
            assert len(payload['records']) == 100
            assert 'unrelated internal fact' not in encode(payload)
            assert payload['file_kinds'] == ['python_symbol_fact']
            chosen = next(r['id'] for r in payload['records'] if r['file'][0] == 'docs/file-73.py')
            return {'ids': [chosen]}
        assert [r['id'] for r in payload['records']] == ['node-73']
        return {'ids': ['node-73']}

    selected = select_code_context(context, 'Fix tests and docs without expanding directories', query)
    assert [r['id'] for r in selected] == ['node-73']
    assert stages == [True, False]


def test_compact_file_rows_preserve_all_summary_information_and_stable_local_ids():
    from subllm.code_context import file_inventory

    definition = context_record(identity='canonical-definition')
    call = context_record(identity='canonical-call')
    call['statement']['kind'] = 'call_fact'
    call['source']['symbol'] = 'call_site'
    startup = context_record(name='src/startup.py', identity='canonical-startup')
    records = [definition, call, startup]
    from subllm.code_context import file_kinds
    assert file_kinds(CodeContext(records, {}, {})) == ['call_fact', 'python_symbol_fact']
    inventory = file_inventory(CodeContext(records, {}, {}))
    assert inventory == file_inventory(CodeContext(list(reversed(records)), {}, {}))
    assert inventory == [
        {'id': 'file:0', 'file': ['src/auth.py', 2, [0, 1], ['allow', 'call_site']]},
        {'id': 'file:1', 'file': ['src/startup.py', 1, [1], ['allow']]},
    ]
    assert {r['id'] for r in records} == {'canonical-definition', 'canonical-call', 'canonical-startup'}


def test_large_file_inventory_shards_symbols_within_page_budget():
    from subllm.code_context import file_inventory
    from subllm.code_context_limits import PAGE_BYTES

    symbols = [f'symbol_{i:05d}_' + 'x' * 60 for i in range(1200)]
    records = []
    for index, symbol in enumerate(symbols):
        record = context_record(identity=f'node-{index}')
        record['source']['symbol'] = symbol
        records.append(record)
    context = CodeContext(records, {}, {})
    inventory = file_inventory(context)
    assert len(inventory) > 1
    assert all(row['file'][0] == 'src/auth.py' for row in inventory)
    assert all(row['file'][1] == len(records) for row in inventory)
    assert len({row['id'] for row in inventory}) == len(inventory)
    assert all(len(encode(row).encode()) + 3 <= PAGE_BYTES for row in inventory)
    assert sorted(symbol for row in inventory for symbol in row['file'][3]) == symbols
    assert sum(len(page) for page in pages(inventory)) == len(inventory)
    assert inventory == file_inventory(CodeContext(list(reversed(records)), {}, {}))


def test_sharded_file_inventory_id_selects_the_whole_file():
    symbols = [f'symbol_{i:05d}_' + 'x' * 60 for i in range(1200)]
    records = []
    for index, symbol in enumerate(symbols):
        record = context_record(identity=f'node-{index}')
        record['source']['symbol'] = symbol
        records.append(record)
    records.append(context_record(name='src/unrelated.py', identity='unrelated'))
    context = CodeContext(records, {'src/auth.py': b'def allow(user):\n    return True\n', 'src/unrelated.py': b''}, {})
    stages = []

    def query(function, instruction, payload):
        if 'file inventory stage' in instruction:
            stages.append('inventory')
            chosen = next(r['id'] for r in payload['records'] if r['file'][0] == 'src/auth.py')
            return {'ids': [chosen]}
        stages.append('detail')
        assert {r['source']['path'] for r in payload['records']} == {'src/auth.py'}
        return {'ids': [payload['records'][0]['id']] if stages.count('detail') == 1 else []}

    selected = select_code_context(context, 'repair authentication', query)
    assert stages[0] == 'inventory'
    assert [r['source']['path'] for r in selected] == ['src/auth.py']


def test_facade_exposes_submodule_implementations():
    from subllm import (
        code_context,
        code_context_extraction,
        code_context_records,
        code_context_safety,
        code_context_selection,
    )
    assert code_context.read_extraction is code_context_extraction.read_extraction
    assert code_context.extract_context is code_context_extraction.extract_context
    assert code_context.runtime_digest is code_context_extraction.runtime_digest
    assert code_context.unique_records is code_context_records.unique_records
    assert code_context.restore_excerpt is code_context_records.restore_excerpt
    assert code_context.select_code_context is code_context_selection.select_code_context
    assert code_context.safe_path is code_context_safety.safe_path


def test_oversized_individual_source_is_skipped_instead_of_aborting(tmp_path):
    from subllm import code_context_extraction

    (tmp_path / 'small.py').write_text('value = 1\n', encoding='utf-8')
    with (tmp_path / 'big.yaml').open('wb') as handle:
        handle.truncate(code_context_extraction.MAX_FILE_BYTES + 1)

    sources = code_context_extraction._collect_sources(tmp_path, ['big.yaml', 'small.py'])

    assert list(sources) == ['small.py']
    assert sources['small.py'] == b'value = 1\n'


def test_aggregate_source_budget_still_fails_closed(tmp_path, monkeypatch):
    from subllm import code_context_extraction

    (tmp_path / 'a.py').write_text('aaaaa\n', encoding='utf-8')
    (tmp_path / 'b.py').write_text('bbbbb\n', encoding='utf-8')
    monkeypatch.setattr(code_context_extraction, 'MAX_SOURCE_BYTES', 6)

    with pytest.raises(CompletionError, match='source snapshot exceeds extraction budget'):
        code_context_extraction._collect_sources(tmp_path, ['a.py', 'b.py'])
