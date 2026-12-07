"""Read-only Hermes nesting fixture. No argument = preflight only. --run requires a brief.
Run with the installed Hermes Python, from the default profile. No global/profile config edits.
"""
import argparse
import json
import os
import tempfile
from contextlib import ExitStack, chdir
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

SUP, WORK = 'code-supervisor', 'local-coding-worker'
ASTRA, SONNET = 'gpt-6.2-astra', 'claude-sonnet-5.5'

def check(ok, text):
    if not ok: raise SystemExit('Preflight stopped: '+text)

def execute(brief):
    from hermes_cli.profiles import get_profile_dir
    from hermes_cli.managed_scope import get_managed_dir
    from hermes_constants import get_hermes_home
    from hermes_cli.config import load_config_readonly
    from tools.delegate_tool_routes import delegated_profile_scope, resolve_task_routes, schema_extension
    from hermes_cli.plugins import discover_plugins
    from tools.delegate_tool_toolsets import _resolve_child_toolsets
    from model_tools import get_tool_definitions
    root=get_profile_dir('default').resolve()
    check(root==get_hermes_home().resolve(),'launch from default')
    check(get_managed_dir() is None and not os.getenv('HERMES_MANAGED_DIR'),'never replace a managed policy')
    check(not os.getenv('HERMES_KANBAN_TASK') and not os.getenv('HERMES_IGNORE_USER_CONFIG'),'not a managed worker or ignore-config session')
    # Verify the real native supervisor allowlist independently, before the test-process overlay.
    discover_plugins()
    with delegated_profile_scope(get_profile_dir(WORK)):
        wc=load_config_readonly(); worker=wc.get('model',{}); worker_tag=worker.get('default')
        check(worker.get('provider')=='custom' and isinstance(worker_tag,str) and worker_tag.strip()
              and not wc.get('fallback_providers'),'configure the local-only worker and select its exact tag first')
    with delegated_profile_scope(get_profile_dir(SUP)):
        sc=load_config_readonly(); props,_=schema_extension(sc['delegation']); rc=sc['delegation']['backends']['profile_routes']
        check(rc['default']==WORK and props.get('profile',{}).get('enum')==[WORK],'supervisor native worker route unavailable')
    scratch=root/'cache'/'scratch'; scratch.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(prefix='nesting-readonly-',dir=scratch) as area, ExitStack() as stack:
        fixture=Path(area); policy=fixture/'policy'; policy.mkdir(); cwd=fixture/'empty-workspace'; cwd.mkdir()
        # Test fixture only. Hermes reads this documented managed layer in this process only.
        # Both selectors are explicitly supplied by the test. The two real profiles keep their
        # own credentials, model, persona and default-route settings. Never alter live routing.
        rows=[{'name':'default','description':'Existing default; not a test hop.'},{'name':SUP,'description':'First hop. Review and delegate one bounded, text-only task.'},{'name':WORK,'description':'Second hop. Evaluate the provided text; no tools.'}]
        spec={'delegation':{'backend':'profile_routes','backends':{'profile_routes':{'profiles':rows}},'max_spawn_depth':2,'max_concurrent_children':1,'max_iterations':6,'oneshot_max_children':2,'inherit_mcp_toolsets':False,'worktree_isolation':False,'subagent_auto_approve':False},'approvals':{'mode':'manual'},'platform_toolsets':{'cli':['delegation']}}
        # JSON is a YAML subset. This new file is not any user's config.yaml.
        (policy/'config.yaml').write_text(json.dumps(spec),encoding='utf-8'); os.environ['HERMES_MANAGED_DIR']=str(policy); os.environ['HERMES_SINGLE_QUERY_SESSION']='1'
        stack.enter_context(chdir(cwd))
        top=load_config_readonly(); check(top['model']['default']==ASTRA and top['delegation']['max_spawn_depth']==2,'root model or test depth changed')
        check(not top.get('mcp_servers') and not top.get('hooks'),'unexpected default MCP servers/hooks')
        en=['delegation']; dis=top.get('agent',{}).get('disabled_toolsets') or []
        for origin, target, model, role in [('default',SUP,SONNET,'orchestrator'),(SUP,WORK,worker_tag,'leaf')]:
            with delegated_profile_scope(get_profile_dir(origin)):
                c=load_config_readonly(); check(not c.get('mcp_servers') and not c.get('hooks'),'unexpected hooks or MCP servers in '+origin)
                check(c['delegation']['max_spawn_depth']==2 and c['delegation'].get('orchestrator_enabled',True) and not c['delegation']['inherit_mcp_toolsets'],'unexpected delegation policy')
                parent=SimpleNamespace(enabled_toolsets=en,disabled_toolsets=dis)
                rs,err=resolve_task_routes([{'goal':'preflight only: do not spawn','profile':target}],c['delegation'],parent)
                check(not err and len(rs)==1 and not rs[0].error,'route did not resolve: '+origin+' -> '+target)
                r=rs[0]; host=urlsplit(r.creds.get('base_url') or ''); expected=(('https','api.business.githubcopilot.com',None) if target==SUP else ('http','localhost',11434))
                check((host.scheme,host.hostname,host.port)==expected,'unexpected endpoint for '+target)
                check(r.creds.get('model')==model and r.profile_home is not None and r.profile_home.resolve()==get_profile_dir(target).resolve(),'wrong profile/model')
                en,dis=_resolve_child_toolsets(parent,None,role)
                names=[t['function']['name'] for t in get_tool_definitions(enabled_toolsets=en,disabled_toolsets=dis,quiet_mode=True)]
                check(set(names)==({'delegate_task'} if target==SUP else set()),'unexpected tool surface for '+target)
                print(f'{origin} -> {target}: {model}; tools: {names}',flush=True)
        if brief is None:
            print('PREPARED: no conversation, no agent spawned, no inference.');return
        from hermes_cli.runtime_provider import resolve_runtime_provider
        from run_agent import AIAgent
        rt=resolve_runtime_provider(target_model=ASTRA);check(urlsplit(rt['base_url']).hostname=='api.business.githubcopilot.com','wrong root endpoint')
        events=[]
        def progress(kind,*args,**kw):
            if kind in ('subagent.start','subagent.complete'):
                record={k:kw[k] for k in ('subagent_id','parent_id','model','status','child_session_id','toolsets') if k in kw};record['event']=kind;events.append(record);print('RUNTIME',json.dumps(record),flush=True)
        agent=AIAgent(**{k:rt[k] for k in ('provider','api_mode','api_key','base_url','request_overrides','credential_pool','requested_provider') if k in rt},model=ASTRA,enabled_toolsets=['delegation'],disabled_toolsets=top.get('agent',{}).get('disabled_toolsets') or [],platform='cli',cwd=str(cwd),skip_context_files=True,skip_memory=True,skip_background_review=True,quiet_mode=True,tool_progress_callback=progress,max_iterations=6,run_budget_seconds=300,checkpoints_enabled=False)
        try:
            check(set(getattr(agent, 'valid_tool_names', ()))=={'delegate_task'},'unexpected root tool surface')
            result=agent.run_conversation('Read-only two-level routing exercise. You MUST use delegate_task with profile code-supervisor. Instruct Sonnet to break the brief down and make exactly one delegate_task call to profile local-coding-worker with the self-contained text, non-goals and acceptance check. Sonnet must review the actual returned result. No edits, files, shell, messages, external actions or other routes. Report failures as failures. User brief:\n'+brief)
            print('REPLY:',result.get('final_response') or '(no reply)')
            done=[e for e in events if e['event']=='subagent.complete' and e.get('status')=='completed']
            supervisors={e.get('subagent_id') for e in done if e.get('model')==SONNET and e.get('subagent_id') and not e.get('parent_id')}
            if not any(e.get('model')==worker_tag and e.get('parent_id') in supervisors for e in done):
                raise SystemExit('No verified two-level completion in runtime events. Inspect session evidence; do not infer success from the reply.')
            print('VERIFIED: nested parent/child completion receipts; review the reply against the brief.')
        finally:
            agent.close()

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',metavar='BRIEF',help='actually run the specified text-only brief'); args=p.parse_args()
    execute(args.run)
