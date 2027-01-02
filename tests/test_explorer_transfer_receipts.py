import asyncio
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.mcp_app import build_mcp
from tests.test_server_action_batch import _uia_batch_core


@pytest.mark.parametrize('op', ['copy_files', 'move_files'])
@pytest.mark.parametrize('detail', ['full', 'compact'])
@pytest.mark.parametrize('batch', [False, True])
@pytest.mark.parametrize('verified,unverified', [(['a.txt', 'b.txt'], []), (['a.txt'], ['b.txt']), ([], ['a.txt', 'b.txt'])])
def test_transfer_public_receipt(op, detail, batch, verified, unverified):
    core, adapter = _uia_batch_core()
    adapter.capabilities = {**adapter.capabilities, 'copy_files': True, 'move_files': True}
    original = adapter.dispatch

    def dispatch(surface, action, node_id=None):
        result = original(surface, action, node_id)
        if action['op'] == op:
            result.update(transferred=verified, verified=verified, destination='Archive')
            if unverified:
                result['unverified'] = unverified
        return result

    adapter.dispatch = dispatch
    server, pool = build_mcp(core, profile='full')
    action = {'op': op, 'names': ['a.txt', 'b.txt'], 'destination': 'Archive'}

    async def request():
        async with create_connected_server_and_client_session(server) as session:
            args = {'detail': detail, **({'actions': [action, {'op': 'key', 'chord': 'ENTER'}]} if batch else {'action': action})}
            return await session.call_tool('act', args)

    try:
        response = asyncio.run(request())
        assert not response.isError
        envelope = json.loads(response.content[0].text)
        assert 'error' not in envelope, envelope
        data = envelope['data']
        item = data['steps'][0] if batch else data
        assert item['transferred'] == verified
        assert item['destination'] == 'Archive'
        assert item.get('unverified', []) == unverified
        summary = '\n'.join(c.text for c in response.content[1:])
        assert ('result: unverified' if unverified else 'result: verified') in summary
        assert len(adapter.dispatched) == (1 if unverified or not batch else 2)
        assert 'retry' not in summary.lower()
    finally:
        pool.shutdown()
        core.close()


def test_transfer_dispatch_failure_stops_batch():
    core, adapter = _uia_batch_core()
    adapter.capabilities = {**adapter.capabilities, 'copy_files': True, 'move_files': True}
    adapter.dispatch_error = AdapterError('action_failed', 'transfer refused')
    try:
        result = core.act([{'op': 'copy_files', 'names': ['a.txt'], 'destination': 'Archive'}, {'op': 'key', 'chord': 'ENTER'}])
        assert result['data']['status'] == 'stopped'
        assert result['data']['steps'][0]['error']['code'] == 'action_failed'
        assert len(adapter.dispatched) == 1
    finally:
        core.close()


def test_uncertain_transfer_suppresses_retry_guidance():
    from grounder_tool.server.uia_serialization import compact_uia_act_receipt

    data = {'steps': [{'transferred': [], 'unverified': ['a.txt'], 'destination': 'Archive'}],
            'no_progress': {'warning': 'retry'}, 'next_call': {'tool': 'act'}}
    result = compact_uia_act_receipt(data, 'uia-1')
    assert 'no_progress' not in result
    assert 'next_call' not in result
