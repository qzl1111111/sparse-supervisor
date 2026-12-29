"""Check the archived files, answer writes, timing and score arithmetic. No network or replay."""
from pathlib import Path
from datetime import datetime
import json
import hashlib
import re

ROOT=Path(__file__).resolve().parent

def read(name):
    return json.loads((ROOT/name).read_text(encoding="utf8"))

def check(ok,what):
    if not ok:
        raise ValueError(what)

def date(raw):
    return datetime.fromisoformat(raw.replace('Z','+00:00'))

def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def written_bytes(group,events):
    # Parse strings as data only. Never run commands or shell fragments in a trace.
    actions=[x["input"] for x in events if x.get("kind")=="shell" and "Set-Content" in x["input"]]
    if group=="none":
        check(len(actions)==1,group)
        body=actions[0].split("const content = "+chr(96),1)[1].split(chr(96)+";",1)[0].replace("\\\\","\\")
        return (body+"\r\n").encode()
    check(len(actions)==(1 if group=="previous" else 2),group)
    cmd=json.JSONDecoder().raw_decode(actions[0].split('{cmd:',1)[1])[0]
    body=cmd.split("@'\n",1)[1].split("\n'@",1)[0]+"\r\n"
    if group=="expanded":
        before,after=re.search(r"\.Replace\('([^']+)','([^']+)'\)",actions[1]).groups()
        check(body.count(before)==1,"unexpected edit")
        body=body.replace(before,after)+"\r\n"
    return body.encode()

def main():
    manifest=(ROOT/"SHA256SUMS").read_text(encoding="utf8").splitlines()
    listed=set()
    for line in manifest:
        h,path=line.split("  ",1)
        target=(ROOT/path).resolve()
        check(target.is_relative_to(ROOT) and path not in listed,path)
        check(digest(target)==h,path)
        listed.add(path)
    paths={p.relative_to(ROOT).as_posix() for p in ROOT.rglob('*') if p.is_file() and p.name!="SHA256SUMS" and "__pycache__" not in p.parts}
    check(paths==listed,"unlisted or missing files")
    meta=read("artifacts/run-record.json")
    idx=read("traces/index.json")
    scores=read("scoring.json")
    for item in ("questions","rubric","none","previous","expanded"):
        name=item+".md"
        check(digest(ROOT/"artifacts"/name)==meta["sha256"][name],name)
    prep=idx["preparation"]
    check(len(prep)==4 and len(idx["runs"])==3,"incomplete record")
    for name in ("questions.md","rubric.md"):
        h=meta["sha256"][name]
        check(h in prep[-1]["text"].lower(),"preparation hash missing")
        raw=(ROOT/"artifacts"/name).read_text("utf8")
        check(any(raw in x["text"] for x in prep if x["kind"]=="write"),name)
    check(len(set(x["thread_id_sha256"] for x in idx["runs"]))==3,"duplicate runs")
    check(len(scores["questions"])==12,"expected 12 questions")
    for header in idx["runs"]:
        name=header["condition"]
        session=read("traces/"+name+".json")
        check(all(session[k]==v for k,v in header.items()),"index and trace differ")
        opts=header["launch"]["metadata"]
        check(header["model"]==opts["model"]==meta["model"] and header["effort"]==opts["reasoning_effort"]==meta["reasoning_effort"] and opts["fork_turns"]=="none",name)
        check(header["status"]=="completed" and date(prep[-1]["at"])<date(header["launch"]["at"])<=date(header["session_at"]),name)
        events=session["events"]
        calls=[x for x in events if "tool" in x]
        times=[date(e['at']) for e in events]
        check(times==sorted(times) and times[-1]<=date(header["completed_at"]),name)
        check(len(calls)==header["tool_calls"] and len(set(x["call_id_sha256"] for x in calls))==len(calls),name)
        check(all(date(x["at"])<=date(x["return"]["at"])<=date(header["completed_at"]) for x in calls),name)
        check([x["process"]["ordinal"]for x in calls if "process"in x]==list(range(1,header["shell_executions"]+1)),name)
        check(any(x["return"].get("question_text_matches") for x in calls),name)
        answer=(ROOT/"artifacts"/(name+".md")).read_bytes()
        check(written_bytes(name,events)==answer,name+" write differs from answer file")
        check(len(re.findall(r'(?m)^## \d+',answer.decode()))==12,name)
        marks=[x[name] for x in scores["questions"]]
        check(all(re.fullmatch("[01]{2}",x) for x in marks),name)
        a,b=(sum(x.count("1")for x in block)for block in (marks[:6],marks[6:]))
        check([a,b,a+b]==scores["totals"][name],name+" totals")
        print(f"{name:10s} {a:2d} + {b:2d} = {a+b:2d}/24   {len(calls)} tool calls   answer bytes match")
    print("PASS: archive consistency only. No model was called. Provenance and scientific grading require separate review.")

if __name__=="__main__":
    main()
