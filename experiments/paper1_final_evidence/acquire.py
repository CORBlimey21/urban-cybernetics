"""Public FHWA catalogue, site attachments and time-bounded trajectory exports."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.parse import urlencode

BASE = "https://data.transportation.gov"
VIEW = "8ect-6jqj"
# Archive epoch extent differs from the nominal labels. Project every official
# I-80 row, including tails, with a separate empty gap outside these windows.
RANGES = ((1113433100000,1113434100000),(1113434100000,1113434400000),(1113436700000,1113438740000))


def fetch(out, name, url):
    f = out / name
    pending = f.with_suffix(f.suffix+".part")
    if not f.exists():
        receipt = subprocess.check_output(["curl","-fLsS","--compressed","--retry","3","--max-time","85",
            "-w","%{url_effective}",url,"-o",str(pending)],text=True)
        pending.rename(f)
        ident = {"source_url":url,"effective_url":receipt,"utc":datetime.now(timezone.utc).isoformat(),
                 "sha256":hashlib.file_digest(f.open("rb"),"sha256").hexdigest(),"bytes":f.stat().st_size}
        f.with_suffix(f.suffix+".receipt.json").write_text(json.dumps(ident,indent=2)+"\n")
    return f


def query(params):
    return f"{BASE}/resource/{VIEW}.csv?"+urlencode(params)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("action",choices=("count","i80","documentation"))
    opt=parser.parse_args()
    opt.directory.mkdir(parents=True,exist_ok=True)
    job = lambda n,u: (opt.directory,n,u)
    if opt.action=="documentation":
        jobs=[job("portal_metadata.json",f"{BASE}/api/views/{VIEW}.json"),
              job("I-80_Metadata_Documentation.pdf",f"{BASE}/api/views/{VIEW}/files/dbec670b-e6a7-4b9d-8dce-d3630034610e?download=true"),
              job("I-80_fact_sheet.pdf","https://www.fhwa.dot.gov/publications/research/operations/06137/06137.pdf"),
              job("i80_video_catalogue.json",f"{BASE}/api/views/2577-gpny.json")]
    elif opt.action=="count":
        jobs=[job("i80_count.csv",query({"$select":"count(*),min(global_time),max(global_time)",
                                        "$where":"location='i-80'"}))]
    else:
        jobs=[]
        for low,high in RANGES:
            for a in range(low,high,60000):
                b=min(high,a+60000)
                condition=f"location='i-80' and global_time >= {a} and global_time < {b}"
                url=query({"$select":"vehicle_id,frame_id,total_frames,global_time,local_x,local_y,v_length,v_class,lane_id",
                           "$where":condition,"$order":"global_time,vehicle_id","$limit":"500000"})
                jobs.append(job(f"i-80_{a}_{b}.csv",url))
    with ThreadPoolExecutor(max_workers=10) as pool:
        for path in pool.map(lambda args:fetch(*args),jobs):
            print(path.name,path.stat().st_size,flush=True)


if __name__=="__main__":
    main()
