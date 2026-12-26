from pathlib import Path
import os, re, subprocess, tempfile, sys
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from plainc.app_tests import Visitor, perform, site_address, split_tests
from plainc.syntax import split_sentences

flag="--mixed-fixtures-preview"
manifest='{"notes":[{"name":"First","code":"A"},{"name":"Second","code":"B"}],"state":"initial file seed"}'
cmds=[[sys.executable,str(root/"engc.py")],[os.getenv("PLAIN_PREVIEW_RUST",str(root/"target-fast/debug/plain"))]]
for compiler in cmds:
    with tempfile.TemporaryDirectory() as d:
        d=Path(d); tmp=d/"tmp"; tmp.mkdir()
        cache=d/"cache"; cache.mkdir(mode=0o700)
        app=d/"app.eng"
        for variant in (False,True):
            code=(root/"tests"/"fixtures"/"mixed-preview-notes.eng").read_text()
            if variant:
                code=code.replace("local file changed","workshop file changed").replace('show a button "Add".','show a heading "Workshop".\n  show a button "Add".')
            app.write_text(code)
            for name in ("notes.db","state.txt"): (d/name).write_bytes(b"caller sentinel")
            def go(args,width,ambient=None):
                env=dict(os.environ,TMPDIR=str(tmp),TEMP=str(tmp),TMP=str(tmp),PLAIN_NO_UPDATE_CHECK="1")
                env.pop("PLAIN_LITERAL_SCREEN_WORKERS",None)
                if width: env["PLAIN_LITERAL_SCREEN_WORKERS"]=width
                env.update(ambient or {})
                p=subprocess.run([*compiler,"test","app.eng",*args],cwd=d,env=env,capture_output=True,text=True,timeout=150)
                if flag in args: assert not list(tmp.iterdir())
                for name in ("notes.db","state.txt"): assert (d/name).read_bytes()==b"caller sentinel"
                return p.returncode,p.stdout,p.stderr
            serial=go([flag,manifest],None)
            assert [line for line in serial[1].splitlines() if line.startswith(("PASS","FAIL"))]==[
                "PASS First","FAIL Mismatch","PASS Fresh","PASS Tail"],serial
            assert go([flag,manifest],"4",{"PLAIN_OBJECT_CACHE":str(cache)})==serial
            assert not list(cache.iterdir())
            for args in ([flag,'{"notes":[],"notes":[],"state":""}'],[flag,manifest,"--fixtures","[]"],[flag,manifest,"--incremental"]):
                result=go(args,"4")
                assert result[0] and not result[1] and result[2], result
            app.write_text(code.replace('"state.txt"','"outside.txt"'))
            result=go([flag,manifest],"4")
            assert result[0] and not result[1] and "outside finite preview" in result[2],result
        app.write_text('on the "Home" screen\n  say the contents of the file "state.txt".\nthat\'s all.\ntest "Legacy"\n  expect the screen to show "legacy text".\nthat\'s all.\n')
        legacy=['--fixtures','[["state.txt","legacy text"]]']
        result=go(legacy,None)
        assert result[0]==0 and "PASS Legacy" in result[1],result
        app.write_text('''a note has a name.
the app keeps notes in the database "notes.db".
on the "Home" screen
  show a button "Add".
  for every note in the notes, show a card with the name of note.
that's all.
when someone taps "Add"
  add a new note with name "Native stock" to the notes.
that's all.
test "Ordinary managed database"
  tap "Add".
  expect the screen to show "Native stock".
that's all.
''')
        # Build an ordinary native binary even when the reference test command interprets.
        stock=d/"stock"
        stock.mkdir()
        exe=stock/"app"
        env={k:v for k,v in os.environ.items() if not k.startswith("PLAIN_EXPERIMENTAL_")}
        env.update(PLAIN_NO_UPDATE_CHECK="1",PORT="0",PLAIN_WEB_EXIT_AFTER="20")
        subprocess.run([*compiler,"build",str(app),"-o",str(exe)],cwd=stock,env=env,
                       check=True,capture_output=True,timeout=150)
        _, cases=split_tests(split_sentences(app.read_text(),str(app)))
        assert len(cases)==1
        with subprocess.Popen([str(exe)],cwd=stock,env=env,stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True) as proc:
            ready, reader=site_address(proc)
            try:
                line=ready.get(timeout=15)
                match=re.fullmatch(r"The site is running at http://localhost:([0-9]+)",line)
                assert match, line
                visitor=Visitor(int(match[1]))
                visitor.open("/")
                problem=perform(visitor,cases[0],0,None)
                assert not problem and (stock/"notes.db").is_file(),problem
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=10)
                reader.join(timeout=10)
    print("PASS public entry:",compiler,flush=True)
