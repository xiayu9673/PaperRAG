"""Only the fixed, public synthetic corpus can be read by this opt-in experiment."""
import argparse
import hashlib
import json
import subprocess
import tempfile
import time
from datetime import datetime,timezone

from protocol import HERE,MODEL,ORDERS,prompt
from paper_rag.review_eval.transport import resolve,_command,_answer
from paper_rag.review_agent import _environment,reported_settings

def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()

def run():
    p=argparse.ArgumentParser()
    p.add_argument("--live-synthetic",action="store_true",required=True)
    p.parse_args()
    for line in (HERE/"frozen.sha256").read_text().splitlines():
        digest,name=line.split()
        if hashlib.sha256((HERE/name).read_bytes().replace(b"\r\n",b"\n")).hexdigest()!=digest:
            raise ValueError("Frozen inputs changed")
    if sha((HERE/"synthetic.json").read_text("utf8"))!="accb0ee7929917273d242440c79fe442b22891bae66bb81767fc2b73c73501bf":
        raise ValueError("Only the original synthetic cases may be used")
    client=resolve(None,"codex",MODEL)
    args=_command(client)
    args=args[:-1]+["-c","features.apps=false","-c","features.hooks=false","-c","features.memories=false",
                   "-c","features.computer_use=false","-c","features.multi_agent_v2=false","-c","project_doc_max_bytes=0","-"]
    directory=HERE/"runs"
    directory.mkdir(exist_ok=True)
    for order in ORDERS:
        for topic in "AB":
            first={}
            for phase in ("open","synth","counter"):
                file=directory/f"{topic}-{order}-{phase}.json"
                request=prompt(topic,order,phase,first)
                if file.exists():
                    log=json.loads(file.read_text("utf8"))
                    if log["input"]!=sha(request):
                        raise ValueError("Mismatched input")
                else:
                    log=dict(topic=topic,order=order,stage=phase,input=sha(request),requested=MODEL,effort="medium",
                             start=datetime.now(timezone.utc).isoformat(),attempts=[])
                    for attempt in range(2):
                        started=time.monotonic()
                        print("start",file.name,attempt+1,flush=True)
                        step={}
                        try:
                            with tempfile.TemporaryDirectory(prefix="qual-eval-") as isolated:
                                proc=subprocess.run(args,cwd=isolated,env=_environment(),input=request.encode(),
                                   stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=300)
                            step["exit"]=proc.returncode
                            raw=proc.stdout.decode()
                            if proc.returncode:raise ValueError("incomplete")
                            result,meta=_answer(client,raw)
                            step["usage"]=meta["usage"]
                            step["reported"]=next((reported_settings(line) for line in raw.splitlines() if reported_settings(line)),None)
                            step["raw"]=result
                            data=json.loads(result)
                            if not isinstance(data,dict):raise ValueError("not object")
                            step["ok"]=True
                        except (ValueError,KeyError,RuntimeError,subprocess.TimeoutExpired) as err:
                            step["error"]=type(err).__name__
                        step["elapsed"]=round(time.monotonic()-started,2)
                        log["attempts"].append(step)
                        print("finish",file.name,step.get("ok",False),step.get("elapsed"),step.get("usage"),flush=True)
                        if step.get("ok"):break
                    temp=file.with_suffix(".tmp")
                    temp.write_text(json.dumps(log,ensure_ascii=False,indent=2)+"\n","utf8")
                    temp.rename(file)
                last=log["attempts"][-1]
                if phase=="open" and last.get("ok"):
                    first={r[0]:r[2] for r in json.loads(last["raw"]).get("codes",[]) if isinstance(r,list) and len(r)==5}
                if not last.get("ok") and not last.get("raw"):
                    raise RuntimeError("No verified answer; check subscription and availability")
if __name__=="__main__":
    run()
