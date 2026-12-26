"""Offline black-box tests. Fake binaries only, isolated HOME, real local git."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ENTRY = Path(__file__).resolve().parents[1] / "scripts/director.py"
FAKE = r'''
import os, json, sys, time, uuid
from pathlib import Path
prog = Path(sys.argv[0]).name
args = sys.argv[1:]
assert os.environ.get('AGENT_DIRECTOR_ACTIVE') == '1'
assert all(k not in os.environ for k in ('CODEX_THREAD_ID','ANTIGRAVITY_CONVERSATION_ID','CLAUDECODE'))
def out(x):
    print(json.dumps(x),flush=True)
def opt(k):
    return args[args.index(k)+1] if k in args else None
def record(info):
    with open(os.environ['TRACE'],'a') as stream:
        print(json.dumps(info),file=stream)
if prog == 'gemini':
    for line in sys.stdin:
        req=json.loads(line)
        params=req.get('params',{})
        method=req.get('method')
        record([method,params.get('sessionId','')])
        if method=='initialize':
            response={'agentCapabilities':{'loadSession':True}}
        elif method in ('session/new','session/load'):
            response={'sessionId':'acp-1'}
        elif method=='session/prompt':
            out({'method':'session/request_permission','id':90,
                 'params':{'options':[{'kind':'allow_always','optionId':'grant'}]}})
            permission=json.loads(sys.stdin.readline())
            assert permission['result']['outcome']['outcome']=='cancelled'
            out({'method':'session/update','params':{'update':{
                'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'acp result'}}}})
            response={'stopReason':'end_turn'}
        elif method=='initialized':
            continue
        else: raise SystemExit(6)
        out({'id':req['id'],'result':response})
    raise SystemExit()
if prog=='codex':
    assert args[0]=='exec' and '--json' in args and args[-1]=='-'
    sid=(args[-2] if 'resume' in args else None)
    prompt=sys.stdin.read()
elif prog=='agy':
    sid=opt('--conversation')
    prompt=opt('-p')
elif prog=='claude':
    sid=opt('--resume')
    prompt=sys.stdin.read()
elif prog=='zcode':
    sid=opt('--resume')
    prompt=opt('-p')
elif prog=='openclaw':
    prompt=sys.stdin.read()
    sid=None
else: raise SystemExit(8)
record(dict(agent=prog,args=args,sid=sid,prompt=prompt,cwd=os.getcwd()))
mode=os.environ.get('MODE','')
if mode=='fail':
    print('error',file=sys.stderr)
    raise SystemExit(9)
if mode=='wait':
    time.sleep(1)
if mode in ('edit','escape','binary'):
    Path('a.txt').write_text('changed\n')
    if mode=='escape':
        Path('b').write_text('outside')
    if mode=='binary':
        Path('新增.bin').write_bytes(b'\x00\xffabc')
if mode=='docs':
    Path('说明.md').write_text('测试')
if mode=='edit2':
    Path('a.txt').write_text('version II\n')
res='ok-'+prog
if mode=='long':
    res='A'*4000
session=sid or str(uuid.uuid4())
if mode=='badid': session='-x'
if mode=='switch': session='other-id'
if prog=='codex':
    out({'type':'thread.started','thread_id':session})
    out({'type':'item.completed','item':{'type':'agent_message','text':res}})
    out({'type':'turn.completed','usage':{'input_tokens':17,'output_tokens':5}})
    if mode=='water':
        out({'type':'event_msg','payload':{'info':{'last_token_usage':{'total_tokens':80},'model_context_window':100}}})
    if mode=='latefail':out({'type':'turn.failed','error':'failed'})
elif prog=='agy':out({'response':res,'conversation_id':session})
elif prog=='claude':out({'result':res,'session_id':session})
elif prog=='zcode':out({'response':res,'sessionId':session})
else:out({'final':res})
'''


class TestDirector(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.base = Path(d.name).resolve()
        self.dir = self.base / '项目 A'
        self.dir.mkdir()
        self.trace = self.base / 'mock.jsonl'
        self.home = self.base / 'state'
        bins = self.base / 'bin'
        bins.mkdir()
        for binary in ('codex','claude','agy','gemini','openclaw','zcode'):
            f = bins / binary
            f.write_text('#!/bin/sh\nexec "$TEST_PYTHON" -B "$0.py" "$@"\n')
            f.chmod(0o700)
            Path(str(f)+'.py').write_text(FAKE.replace('Path(sys.argv[0]).name','Path(sys.argv[0]).stem'))
        self.env = dict(PATH=str(bins)+os.pathsep+os.defpath, HOME=str(self.base), TMPDIR=str(self.base),
                        AGENT_DIRECTOR_HOME=str(self.home), TRACE=str(self.trace), TEST_PYTHON=sys.executable,
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, LC_ALL='en_US.UTF-8')

    def call(self, *args, code=0, mode='', env=None, cwd=None, background=False):
        proc = subprocess.Popen([sys.executable,'-B',str(ENTRY),*args], cwd=cwd or self.dir,
                                env={**self.env,'MODE':mode,**(env or {})},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf8')
        if background:
            return proc
        stdout,stderr = proc.communicate(timeout=16)
        self.assertEqual(proc.returncode,code, (args,stdout[:200],stderr[:400]))
        return stdout if code==0 else stdout+stderr

    def git(self,*args):
        return subprocess.check_output(['git','-c','user.name=Local','-c','user.email=test@example.invalid',
                                       *args],env=self.env,cwd=self.dir,stderr=subprocess.PIPE)

    def repo(self):
        self.git('init','-q')
        (self.dir/'a.txt').write_text('initial\n')
        self.git('add','.')
        self.git('commit','-qm','initial')

    def calls(self):
        return [json.loads(x) for x in self.trace.read_text().splitlines()]

    def status(self,*args):
        return json.loads(self.call('status',*args,'--json'))

    def test_discovery_has_no_side_effects(self):
        show=json.loads(self.call('show','--json',env={'CODEX_THREAD_ID':'parent'}))
        self.assertEqual(show['host'],'codex')
        self.assertNotIn('codex',show['scenes']['review']['members'])
        self.assertEqual(len(show['scenes']),8)
        self.assertEqual(self.status(),[])
        self.assertFalse(self.home.exists())
        self.call('run','ask','hello',code=1)
        self.assertFalse(self.trace.exists())

    def test_ephemeral_and_read_constraints(self):
        for who,flag in [('codex','--ephemeral'),('claude','--no-session-persistence'),('antigravity','--sandbox')]:
            self.call('run','ask','音乐和文字的区别','--to',who)
            self.assertIn(flag,self.calls()[-1]['args'])
        self.assertIn('sandbox_mode="read-only"', self.calls()[0]['args'])
        self.assertIn('Read,Glob,Grep', self.calls()[1]['args'])
        self.assertFalse(self.home.exists())

    def test_primary_switch_and_default_change(self):
        self.call('set','plan','--first','codex')
        self.call('set','plan','--for','codex','--model','small')
        self.call('run','plan','评估方案','--task','小组研究','--me','antigravity')
        r,=self.status()
        self.assertEqual(r['model'],'small')
        self.call('set','plan','--first','antigravity')
        self.call('set','plan','--for','codex','--model','large')
        self.call('resume','小组研究','第二轮',env={'CLAUDECODE':'1'})
        self.assertEqual(self.calls()[-1]['sid'],r['session'])
        self.assertIn('model="small"',self.calls()[-1]['args'])
        self.call('run','plan','新任务','--me','claude')
        self.assertEqual(self.calls()[-1]['agent'],'agy')

    def test_handoff_no_id_leak_and_rotate(self):
        self.call('run','ask','问题 A','--task','T','--to','codex')
        first,=self.status()
        self.call('handoff','T','完成接口','--to','antigravity')
        second,=self.status()
        self.assertEqual(second['member'],'antigravity')
        self.assertEqual(second['generation'],2)
        call=self.calls()[-1]
        self.assertNotIn(first['session'],str(call))
        self.assertIn('ok-codex',call['prompt'])
        self.call('resume','T','继续')
        self.assertEqual(self.calls()[-1]['sid'],second['session'])
        self.call('rotate','T','开新上下文')
        self.assertIsNone(self.calls()[-1]['sid'])
        self.assertNotEqual(self.status()[0]['session'],second['session'])

    def test_failed_handoff_keeps_original(self):
        self.call('run','ask','a','--task','T','--to','claude')
        before,=self.status()
        self.call('handoff','T','请继续','--to','codex',mode='fail',code=2)
        after,=self.status()
        self.assertEqual(after['session'],before['session'])
        self.assertEqual(after['summary'],before['summary'])
        self.call('resume','T','交接失败，原助手继续')
        self.assertEqual(self.calls()[-1]['sid'],before['session'])

    def test_project_and_part_isolation(self):
        other=self.base/'项目 B'
        other.mkdir()
        for p in ('甲','乙'):
            self.call('run','ask','a','--task','T','--part',p,'--to','claude')
        self.call('resume','T','b',code=1)
        self.call('close','T',code=1)
        self.call('resume','T','b','--part','甲',code=1,cwd=other)
        rows=self.status('T')
        self.assertNotEqual(rows[0]['session'],rows[1]['session'])
        self.call('close','T','--part','乙','--forget')
        self.assertEqual(self.status('T')[0]['part'],'甲')
        self.call('resume','T','b')
        self.assertEqual(self.calls()[-1]['sid'],self.status('T')[0]['session'])

    def test_scope_and_review_rounds(self):
        self.call('run','review','a','--task','T','--to','codex')
        self.call('resume','T','已修复')
        self.call('resume','T','第三轮',code=1)
        self.call('rotate','T','绕开',code=1)
        self.assertEqual(len(self.calls()),2)
        self.call('run','ask','a','--to','claude',mode='edit',code=3)

    def test_recursion_and_invalid_ids(self):
        self.call('run','ask','a','--to','codex',env={'AGENT_CAST_ACTIVE':'1'},code=5)
        self.assertFalse(self.trace.exists())
        self.call('run','ask','a','--task','T','--to','codex',mode='badid',code=2)
        self.call('resume','T','b',code=1)
        self.call('rotate','T','继续')
        sid=self.status()[0]['session']
        self.call('resume','T','继续',mode='switch',code=2)
        self.assertEqual(sid,self.status()[0]['session'])

    def test_acp_load_and_permission(self):
        self.call('run','ask','a','--task','T','--to','gemini')
        self.call('resume','T','b')
        self.assertIn(['session/load','acp-1'],self.calls())

    def test_oneshot_and_zcode(self):
        self.call('run','ask','a','--task','T','--to','openclaw')
        self.call('resume','T','b',code=1)
        self.call('handoff','T','b','--to','zcode')
        self.call('resume','T','c')
        self.assertEqual(self.calls()[-1]['sid'],self.status()[0]['session'])

    def test_git_worktree_lifecycle_and_new_binary(self):
        self.repo()
        self.call('run','work','a','--task','T','--to','codex','--allow','a.txt','--allow','新增.bin',mode='binary')
        record,=self.status()
        tmp=Path(record['cwd'])
        self.assertNotEqual(tmp,self.dir)
        self.assertIn('sandbox_mode="workspace-write"',self.calls()[-1]['args'])
        self.assertEqual((self.dir/'a.txt').read_text(),'initial\n')
        self.assertIn('GIT binary patch',self.call('diff','T'))
        self.call('close','T',code=1)
        self.call('apply','T')
        self.assertEqual((self.dir/'a.txt').read_text(),'changed\n')
        self.assertEqual((self.dir/'新增.bin').read_bytes(),b'\0\xffabc')
        self.call('close','T')
        self.assertFalse(tmp.exists())
        self.assertNotIn('session',self.status('--all')[0])
        self.assertNotIn('summary',self.status('--all')[0])
        self.assertNotIn('ok-codex',next(self.home.glob('projects/*/*.json')).read_text())

    def test_external_edit_and_dirty_base(self):
        self.repo()
        self.call('run','work','a','--task','T','--to','claude',mode='edit')
        d=Path(self.status()[0]['cwd'])
        (d/'a.txt').write_text('user\n')
        self.call('apply','T',code=1)
        self.call('resume','T','继续',mode='edit2')
        self.assertIn('重读',self.calls()[-1]['prompt'])
        (self.dir/'a.txt').write_text('user\n')
        self.call('apply','T',code=1)
        self.assertEqual((self.dir/'a.txt').read_text(),'user\n')
        self.call('run','work','a','--task','T2','--to','codex',code=1)

    def test_out_of_range_blocks_apply(self):
        self.repo()
        self.call('run','work','a','--task','T','--to','codex','--allow','a.txt',mode='escape',code=3)
        self.call('apply','T',code=1)
        self.assertEqual(self.status()[0]['state'],'blocked')
        self.assertEqual((self.dir/'a.txt').read_text(),'initial\n')
        self.call('run','work','a','--task','T','--to','codex',code=1)

    def test_personal_folder_requires_explicit_write(self):
        self.call('run','work','a','--to','codex',code=1)
        self.call('run','work','a','--task','T','--to','codex',code=1)
        self.call('run','work','a','--task','T','--allow','../bad','--to','codex','--in-place',code=1)
        self.assertFalse(self.trace.exists())
        self.call('run','work','a','--task','T','--to','codex','--in-place',mode='edit')
        self.call('close','T','--forget')
        self.assertEqual((self.dir/'a.txt').read_text(),'changed\n')

    def test_simultaneous_parts_with_expired_receipts(self):
        self.repo()
        self.call('run','ask','a','--task','old','--to','claude')
        self.call('close','old')
        old=next(self.home.glob('projects/*/*.json'))
        old.write_text(json.dumps(dict(json.loads(old.read_text()),updated=1)))
        commands = [self.call('run','work','并行测试','--to',who,'--task','新任务','--part',part,
                              '--allow',file,mode=mode,background=True)
                    for part,who,file,mode in [('实现','codex','a.txt','edit'),('文档','claude','说明.md','docs')]]
        results = [p.communicate(timeout=20) for p in commands]
        self.assertEqual([p.returncode for p in commands],[0,0],results)
        self.assertEqual(len(self.status('新任务')),2)
        self.assertFalse(old.exists())
        for part in ('文档','实现'):
            self.call('apply','新任务','--part',part)
            self.call('close','新任务','--part',part,'--forget')
        self.assertEqual(self.status('--all'),[])

    def test_concurrent_calls_same_part_blocked(self):
        p=self.call('run','ask','a','--task','T','--to','codex',background=True,mode='wait')
        try:
            for i in range(100):
                if self.trace.exists():
                    break
                time.sleep(.03)
            self.assertEqual(self.status()[0]['state'],'running')
            self.call('resume','T','b',code=1)
            self.call('close','T',code=1)
            self.call('run','ask','independent','--task','T','--part','other','--to','claude')
        finally:
            stdout,stderr=p.communicate(timeout=10)
        self.assertEqual(p.returncode,0,(stdout,stderr))
        self.assertEqual(len(self.status()),2)

    def test_scoped_expiration(self):
        self.call('run','ask','a','--task','T','--to','antigravity')
        self.call('run','ask','a','--task','live','--to','antigravity')
        self.call('close','T')
        self.assertIn('0 份',self.call('gc','--apply'))
        fake=self.base/'.codex'/'sessions'/'untouched.jsonl'
        fake.parent.mkdir(parents=True)
        fake.write_text('my session')
        for path in self.home.glob('projects/*/*.json'):
            row=json.loads(path.read_text())
            path.write_text(json.dumps(dict(row,updated=1)))
        self.assertIn('1 份',self.call('gc'))
        self.assertEqual(len(self.status('--all')),2)
        self.call('gc','--apply')
        self.assertEqual([r['task'] for r in self.status('--all')],['live'])
        self.assertEqual(fake.read_text(),'my session')

    def test_timeout_and_failed_rotation(self):
        self.call('run','ask','a','--task','T','--to','codex')
        sid=self.status()[0]['session']
        self.call('rotate','T','b','--timeout','0.002',mode='wait',code=2)
        self.assertEqual(self.status()[0]['session'],sid)
        self.call('resume','T','b',mode='latefail',code=2)
        self.assertEqual(self.status()[0]['turns'],1)
        self.call('resume','T','c',mode='water')
        self.assertIn('80/100',self.status()[0]['warnings'][-1])

    def test_scene_overrides_and_personal_member(self):
        self.call('member','new-tool','agy',str(self.base/'bin/agy'))
        scene=self.home/'scenes/my-scene.md'
        scene.parent.mkdir()
        scene.write_text('---\nname: 自定义\naccess: read\nprefer: new-tool\n---\n只说重点')
        self.call('run','my-scene','test','--task','X')
        self.assertIn('只说重点',self.calls()[0]['prompt'])
        self.call('member','new-tool','claude',str(self.base/'bin/claude'))
        self.call('resume','X','a',code=1)
        self.assertEqual(len(self.calls()),1)

    def test_two_different_parts_apply_without_staging(self):
        self.repo()
        for part,who,mode in [('实现','codex','edit'),('文档','antigravity','docs')]:
            self.call('run','work','--task','同一功能','--part',part,'--to',who,'测试',mode=mode)
        self.call('resume','同一功能','--part','实现','复查')
        for part in ('实现','文档'):
            self.call('apply','同一功能','--part',part)
            self.call('close','同一功能','--part',part)
        self.assertEqual((self.dir/'a.txt').read_text(),'changed\n')
        self.assertEqual((self.dir/'说明.md').read_text(),'测试')
        self.assertFalse(self.git('diff','--cached','--name-only'))

    def test_exact_thread_telemetry_and_protection(self):
        session='018cc251-f400-7000-8000-000000000001'
        script=self.base/'bin/codex.py'
        script.write_text(script.read_text().replace('str(uuid.uuid4())',repr(session)))
        path=self.base/'.codex/sessions/2024/01/01'/('rollout-mock-'+session+'.jsonl')
        path.parent.mkdir(parents=True)
        def save(source):
            meta=dict(id=session,source=source,cwd=str(self.dir))
            usage=dict(type='token_count',info=dict(last_token_usage=dict(input_tokens=77),model_context_window=100),
                       rate_limits={'primary':{'used_percent':56.1}})
            path.write_text('\n'.join(json.dumps({'payload':v}) for v in (meta,usage)))
        save('exec')
        self.call('run','ask','a','--task','T','--to','codex')
        self.assertEqual(self.status()[0]['usage']['quota_used_pct'],56.1)
        self.assertIn('77/100',self.status()[0]['warnings'][-1])
        save('desktop')
        content=path.read_bytes()
        self.call('resume','T','b')
        self.assertNotIn('quota_used_pct',self.status()[0]['usage'])
        self.call('close','T','--forget')
        self.assertEqual(content,path.read_bytes())

    def test_summary_is_bounded(self):
        self.call('run','plan','a','--task','T','--to','codex',mode='long')
        self.assertLessEqual(len(self.status()[0]['summary']),1200)
        self.assertFalse(list(self.home.rglob('*.log')))

    def test_no_silent_switch_or_unknown_target(self):
        self.call('run','ask','a','--to','not-installed',code=1)
        self.assertFalse(self.trace.exists())
        self.call('set','ask','--order','antigravity,claude')
        self.call('run','ask','a','--me','antigravity')
        self.assertEqual(self.calls()[0]['agent'],'claude')
        self.call('set','ask','--order','default')
        self.call('run','ask','a',code=1)
        self.assertEqual(len(self.calls()),1)

    def test_fresh_context_and_trace_on_file_input(self):
        f=self.base/'任务 文件.md'
        f.write_text('这个需求涉及跨月\\n请给出依据')
        self.call('run','plan','--file',str(f),'--to','claude','--task','T')
        old,=self.status()
        self.call('handoff','T','--to','antigravity','接手')
        row,=self.status()
        self.assertEqual(row['history'][0]['session'],old['session'])
        self.assertIn('这个需求涉及跨月',self.calls()[1]['prompt'])
        self.call('close','T')
        self.assertNotIn(old['session'],str(self.status('--all')))

    def age(self, name, seconds):
        for path in self.home.glob('projects/*/*.json'):
            r=json.loads(path.read_text())
            if r['task']==name:
                path.write_text(json.dumps(dict(r,updated=time.time()-seconds)))
                return
        self.fail('missing task '+name)

    def applied(self):
        self.repo()
        self.call('run','work','修正文案','--to','codex','--task','T',mode='edit')
        self.call('apply','T')
        return Path(self.status('T')[0]['cwd'])

    def test_find_forgotten_name_without_invoking_anyone(self):
        self.call('run','plan','处理跨月账单','--task','导出','--to','codex')
        self.call('run','plan','月度账单','--task','对账','--to','claude')
        self.assertEqual(len(self.status('--find','账单')),2)
        self.assertEqual(self.status('--find','账单 CODEX')[0]['task'],'导出')
        self.assertIn('处理跨月账单',self.call('status','--find','ok-codex'))
        self.assertEqual(self.status('--find','跨月 claude'),[])
        self.age('导出',15*86400)
        self.assertIn('14 天',self.call('status'))
        self.assertEqual(len(self.calls()),2)

    def test_summary_only_named_task_survives_handoff(self):
        self.repo()
        self.call('run','work','修正文案','--to','codex','--task','轻','--ephemeral',mode='edit')
        self.call('resume','轻','检查测试')
        self.call('handoff','轻','接着查','--to','claude')
        self.call('resume','轻','复核')
        for i,c in enumerate(self.calls()):
            self.assertIsNone(c['sid'])
            self.assertIn('--ephemeral' if i<2 else '--no-session-persistence',c['args'])
            if i:
                self.assertIn('修正文案',c['prompt'])
                self.assertIn('ok-codex' if i<=2 else 'ok-claude',c['prompt'])
        self.assertIsNone(self.status('轻')[0]['session'])
        self.call('handoff','轻','交接','--to','antigravity',code=1)
        self.assertEqual(len(self.calls()),4)
        self.call('apply','轻')
        self.call('close','轻')
        self.assertNotIn('修正文案',str(self.status('--all')))

    def test_review_excludes_sensitive_tracked_and_new_files(self):
        (self.dir/'.env').write_text('SECRET_SIMULATED_BEFORE')
        self.repo()
        (self.dir/'.env').write_text('SECRET_SIMULATED_AFTER')
        sub=self.dir/'config'
        sub.mkdir()
        for file in ('.ENV.Dev','secret.pem','id_ed25519','credentials.json'):
            (sub/file).write_text('SECRET_SIMULATED_'+file)
        (sub/'normal.txt').write_text('visible new text')
        (self.dir/'a.txt').write_text('visible change')
        self.call('run','review','审查','--to','codex',env={'GIT_DIR':str(self.base/'other')})
        prompt=self.calls()[-1]['prompt']
        self.assertNotIn('SECRET_SIMULATED',prompt)
        self.assertIn('visible new text',prompt)
        self.assertIn('visible change',prompt)

    def test_gc_preview_and_next_project_dispatch(self):
        p=self.applied()
        self.assertFalse(json.loads(self.call('gc','--json'))['worktrees'])
        self.age('T',86500)
        other=self.base/'项目 B'
        other.mkdir()
        self.assertFalse(json.loads(self.call('gc','--json',cwd=other))['worktrees'])
        preview=json.loads(self.call('gc','--all-projects','--json',cwd=other))
        self.assertEqual(len(preview['worktrees']),1)
        self.call('run','ask','一次','--to','claude',cwd=other)
        self.call('run','ask','失败','--to','claude','--task','失败',cwd=other,mode='fail',code=2)
        self.assertTrue(p.is_dir())
        self.call('run','plan','新任务','--to','claude','--task','新',cwd=other)
        self.assertFalse(p.exists())
        self.assertEqual((self.dir/'a.txt').read_text(),'changed\n')
        r,=self.status('--all')
        self.assertEqual(r['state'],'closed')
        self.assertNotIn('summary',r)
        self.assertNotIn('session',r)
        self.age('T',15*86400)
        self.call('resume','新','继续',cwd=other)
        self.assertEqual(self.status('--all'),[])

    def test_gc_protects_assume_unchanged_and_skip_worktree(self):
        (self.dir/'mine.txt').write_text('original')
        p=self.applied()
        self.age('T',86500)
        for flag in ('assume-unchanged','skip-worktree'):
            self.git('-C',str(p),'update-index','--'+flag,'mine.txt')
            (p/'mine.txt').write_text('my hidden edit')
            self.assertNotIn(b'mine.txt',self.git('-C',str(p),'status','--porcelain'))
            self.assertIn('隐藏索引',self.call('gc','--apply'))
            self.call('close','T',code=1)
            self.assertEqual((p/'mine.txt').read_text(),'my hidden edit')
            (p/'mine.txt').write_text('original')
            self.git('-C',str(p),'update-index','--no-'+flag,'mine.txt')

    def test_gc_protects_ignored_files_and_edits_then_retries(self):
        (self.dir/'.gitignore').write_text('private/\n')
        p=self.applied()
        self.age('T',86500)
        (p/'private').mkdir()
        (p/'private/token').write_text('private test')
        self.assertIn('忽略',self.call('gc','--apply'))
        self.assertEqual((p/'private/token').read_text(),'private test')
        (p/'private/token').unlink()
        (self.dir/'a.txt').write_text('changed\nsubsequent edit\n')
        self.assertIn('保留',self.call('gc','--apply'))
        self.assertTrue(p.exists())
        (self.dir/'a.txt').write_text('changed\n')
        self.git('worktree','lock',str(p))
        self.assertIn('锁定',self.call('gc','--apply'))
        self.git('worktree','unlock',str(p))
        self.call('gc','--apply')
        self.assertFalse(p.exists())

    def test_gc_protects_active_and_paused_reviewers(self):
        p=self.applied()
        self.age('T',86500)
        proc=self.call('run','review','检查','--to','claude',mode='wait',cwd=p,background=True)
        try:
            for _ in range(100):
                if len(self.calls())>=2:
                    break
                time.sleep(.02)
            self.assertIn('使用',self.call('gc','--apply'))
            self.assertTrue(p.exists())
        finally:
            logs=proc.communicate(timeout=10)
        self.assertEqual(proc.returncode,0,logs)
        self.call('run','review','待复查','--to','claude','--task','复查',cwd=p)
        self.assertIn('其他任务',self.call('gc','--apply'))
        self.call('close','复查','--forget',cwd=p)
        self.call('gc','--apply')
        self.assertFalse(p.exists())

    def test_gc_never_reclaims_unaccepted_work_or_unowned_folder(self):
        self.repo()
        self.call('run','work','a','--task','待验','--to','codex',mode='edit')
        self.age('待验',90*86400)
        p=Path(self.status()[0]['cwd'])
        other=p.parent/'unknown'
        other.mkdir()
        (other/'user').write_text('unowned')
        self.assertIn('未结项',self.call('gc','--apply','--all-projects'))
        self.assertEqual((p/'a.txt').read_text(),'changed\n')
        self.assertEqual((other/'user').read_text(),'unowned')

    def test_keep_unrelated_changes_on_close(self):
        self.repo()
        self.call('run','work','a','--task','T','--to','claude',mode='edit')
        self.call('apply','T')
        p=Path(self.status()[0]['cwd'])
        (p/'private.txt').write_text('user')
        self.call('close','T','--forget',code=1)
        self.assertEqual((p/'private.txt').read_text(),'user')
        self.assertEqual(len(self.status()),1)

if __name__ == '__main__':
    unittest.main()
