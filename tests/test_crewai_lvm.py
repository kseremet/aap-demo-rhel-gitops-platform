"""Fixed-script safety, session affinity and strict evidence parsing."""
from contextlib import asynccontextmanager
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace as NS
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('crewai_lvm', ROOT / 'roles/ai_control/files/crewai_lvm.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def reports():
    return {
        'vg': {'report': [{'vg': [{'vg_name': 'vg_data', 'vg_size': '8192', 'vg_free': '4096',
                                  'vg_extent_size': '4096', 'vg_free_count': '1'}]}]},
        'lv': {'report': [{'lv': [{'vg_name': 'vg_data', 'lv_name': 'lv_data',
                                  'lv_path': '/dev/vg_data/lv_data', 'lv_size': '4096',
                                  'lv_attr': '-wi-a-----', 'segtype': 'linear', 'pool_lv': '', 'origin': ''}]}]},
        'pv': {'report': [{'pv': [{'pv_name': '/dev/vdb', 'vg_name': 'vg_data',
                                  'pv_size': '8192', 'pv_free': '4096'}]}]},
    }


class Server:
    def __init__(self, failure=None):
        self.failure, self.calls, self.sessions = failure, [], 0

    @asynccontextmanager
    async def session(self):
        self.sessions += 1
        yield self

    async def list_tools(self):
        return NS(tools=[NS(name=n) for n in ('validate_script', 'run_script')])

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == 'validate_script':
            data = {'token': 'private-token', 'needs_confirmation': False}
            if self.failure == 'confirmation': data['needs_confirmation'] = True
            if self.failure == 'missing_decision': del data['needs_confirmation']
            return NS(isError=self.failure == 'denied', structuredContent=data)
        assert arguments == {'token': 'private-token'}
        text = 'Error executing script: return code 5' if self.failure == 'runtime' else json.dumps(reports())
        return NS(isError=False, content=[NS(text=text)])


def test_shared_session_and_fixed_script():
    server = Server()
    result = m.inspect_lvm(server.session, 'web-01')
    assert server.sessions == 1
    assert [n for n, _ in server.calls] == ['validate_script', 'run_script']
    args = server.calls[0][1]
    assert args['script'] == m.LVM_SCRIPT and args['readonly'] is True
    assert m.LVM_SCRIPT.count('--readonly --nolocking') == 3
    assert result['success'] and result['vg'][0]['vg_free'] == 4096
    assert 'private-token' not in json.dumps(result)


@pytest.mark.parametrize('host', ['localhost', '1.2.3.4', 'web-01;touch /tmp/x', '', 'not-in-fleet'])
def test_unknown_host_never_contacts_server(host):
    server = Server()
    with pytest.raises(m.DiagnosticError): m.inspect_lvm(server.session, host)
    assert not server.sessions


@pytest.mark.parametrize('failure', ['denied', 'confirmation', 'missing_decision', 'runtime'])
def test_failed_validation_or_error_text_is_not_evidence(failure):
    server = Server(failure)
    with pytest.raises(m.DiagnosticError): m.inspect_lvm(server.session, 'web-01')
    if failure != 'runtime': assert len(server.calls) == 1


@pytest.mark.parametrize('invalid', ['missing_report', 'negative', 'nan', 'fraction', 'too_free', 'extents', 'missing_field', 'unknown_vg'])
def test_incomplete_or_inconsistent_capacity_fails_closed(invalid):
    data = copy.deepcopy(reports())
    vg = data['vg']['report'][0]['vg'][0]
    if invalid == 'missing_report': del data['pv']
    if invalid == 'negative': vg['vg_free'] = '-1'
    if invalid == 'nan': vg['vg_size'] = 'NaN'
    if invalid == 'fraction': vg['vg_free'] = '1.5'
    if invalid == 'too_free': vg['vg_free'] = '99999'
    if invalid == 'extents': vg['vg_free_count'] = '2'
    if invalid == 'missing_field': del vg['vg_free']
    if invalid == 'unknown_vg': data['lv']['report'][0]['lv'][0]['vg_name'] = 'unknown'
    with pytest.raises(m.DiagnosticError): m.normalize_report(data)


def test_both_investigators_share_tool_and_generic_gateway_denies_scripts():
    incident = (ROOT / 'roles/ai_control/templates/incident_agent.py.j2').read_text()
    review = (ROOT / 'roles/ai_control/templates/pr_review_agent.py.j2').read_text()
    assert 'call_linux_read_tool, inspect_lvm_capacity,' in incident
    assert 'initial_agent.inspect_lvm_capacity]' in review
    assert 'or tool_name in SCRIPT_TOOLS' in incident
    assert 'if tool.name not in SCRIPT_TOOLS' in incident
