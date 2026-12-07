"""Read-only provisional grouping of expanded rice dataset. Requires Pillow, NumPy.
Run from KRISIVEDA-ML. Does not train or change any source file.
"""
from __future__ import annotations
import argparse, csv, json, re, random
from pathlib import Path
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from PIL import Image, ImageOps

AUG = re.compile(r'(?:^|[^a-z])(?:flip(?:ped)?(?:[_ -]?(?:ver|hor|vertical|horizontal))?|rotat(?:ed|ion|e)?|aug(?:mented|mentation)?|zoom(?:ed)?|shear(?:ed)?|mirror(?:ed)?)(?=$|[^a-z])',re.I)
SPLIT_NAME = re.compile(r'(?:^|[_ .-])(?:train|test|val|valid|validation)(?:[_ .-]|$)',re.I)

def inspect(row):
    try:
        with Image.open(row['absolute_path']) as im:
            im=ImageOps.exif_transpose(im).convert('RGB')
            a=np.asarray(im.resize((24,24),Image.Resampling.LANCZOS),dtype=np.uint8)
        if float(a.astype('float32').mean(axis=2).std())<8: return None,'low_detail'
        variants=[]
        for k in range(4):
            b=np.rot90(a,k)
            for c in (b,np.fliplr(b)):
                pic=Image.fromarray(np.ascontiguousarray(c)).convert('L').resize((9,8),Image.Resampling.LANCZOS)
                g=np.asarray(pic,dtype=np.int16)
                h=sum(int(v)<<i for i,v in enumerate((g[:,:-1]>g[:,1:]).ravel()))
                variants.append((h,np.ascontiguousarray(c)))
        return variants,''
    except Exception as e: return None,'read_error: '+str(e)

class UF:
    def __init__(self,n): self.p=list(range(n));self.sz=[1]*n
    def find(self,x):
        while self.p[x]!=x: self.p[x]=self.p[self.p[x]];x=self.p[x]
        return x
    def join(self,a,b):
        a,b=self.find(a),self.find(b)
        if a==b:return
        if self.sz[a]<self.sz[b]:a,b=b,a
        self.p[b]=a;self.sz[a]+=self.sz[b]

def write(path, rows, fields):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rows)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--audit',type=Path,default=Path('reports/disease_clean_v2/expanded_audit_v1/all_images.csv'))
    p.add_argument('--out',type=Path,default=Path('reports/disease_clean_v2/grouped_candidates_v1'))
    p.add_argument('--workers',type=int,default=4)
    args=p.parse_args();out=args.out.resolve()
    if out.exists():p.error('Output already exists; choose another --out.')
    with args.audit.open(encoding='utf-8-sig',newline='') as f:
        rows=[dict(r) for r in csv.DictReader(f) if r['status']=='candidate_unverified']
    if not rows:p.error('No candidate rows found.')
    if any(not r['class_id'] or not r['sha256'] for r in rows):p.error('Invalid candidate manifest.')
    for r in rows:
        root=Path(r['absolute_path']).resolve()
        if out==root or out in root.parents:p.error('Output overlaps source files.')
    uf=UF(len(rows));buckets=defaultdict(list);thumbs={};hashes={};exact={};pairs=0
    # One original orientation indexed per image; all eight dihedral transforms
    # queried. Four bands guarantee retrieval of hash distance <=3.
    with ThreadPoolExecutor(max_workers=max(1,args.workers)) as pool:
        for i,(r,result) in enumerate(zip(rows,pool.map(inspect,rows))):
            variants,error=result
            name=Path(r['relative_path']).stem
            r['named_augmentation']=str(bool(AUG.search(name))).lower()
            r['named_source_split']=str(bool(SPLIT_NAME.search(name))).lower()
            r['group_read_issue']=error
            if r['sha256'] in exact:uf.join(i,exact[r['sha256']])
            else:exact[r['sha256']]=i
            if variants:
                matched=set()
                for h,thumb in variants:
                    for band in range(4):
                        key=(band,(h>>(16*band))&65535)
                        for j in buckets[key]:
                            if j in matched or (h^hashes[j]).bit_count()>3:continue
                            if float(np.abs(thumb.astype(np.int16)-thumbs[j]).mean())<=8:
                                uf.join(i,j);matched.add(j);pairs+=1
                h,t=variants[0];hashes[i]=h;thumbs[i]=t.astype(np.int16)
                for band in range(4):buckets[(band,(h>>(16*band))&65535)].append(i)
            if (i+1)%1000==0:print(f'Grouped {i+1:,}/{len(rows):,}',flush=True)
    groups=defaultdict(list)
    for i,r in enumerate(rows):groups[uf.find(i)].append(r)
    byclass=defaultdict(list);held=[];rng=random.Random(42);multi=0
    for no,g in enumerate(groups.values(),1):
        gid=f'G{no:07d}'
        for r in g:r['group_id']=gid;r['group_size']=len(g)
        labels={r['class_id'] for r in g}
        if len(labels)>1:
            multi+=1
            for r in g:r['proposed_split']='hold';r['hold_reason']='cross_class_visual_group';held.append(r)
            continue
        eligible=[]
        for r in g:
            reason=r['group_read_issue'] or ('named_augmentation' if r['named_augmentation']=='true' else '')
            if reason:r['proposed_split']='hold';r['hold_reason']=reason;held.append(r)
            else:eligible.append(r)
        if eligible:
            # Retain one representative per likely duplicate group, favor source-new
            # only for representation, never as proof of label quality.
            eligible.sort(key=lambda r:(r['source']!='new',-int(r['width'] or 0)*int(r['height'] or 0),r['relative_path']))
            byclass[eligible[0]['class_id']].append(eligible[0])
            for r in eligible[1:]:r['proposed_split']='hold';r['hold_reason']='near_duplicate_group_member';held.append(r)
    proposed=[]
    for label,items in sorted(byclass.items()):
        rng.shuffle(items);n=len(items)
        # Internal development split only; no claim of independent testing.
        nv=max(1,round(n*.15)) if n>=3 else 0
        nt=max(1,round(n*.15)) if n>=3 else 0
        for i,r in enumerate(items):
            r['proposed_split']='internal_holdout' if i<nt else 'validation' if i<nt+nv else 'train'
            r['hold_reason']='';proposed.append(r)
    fields=list(rows[0]);fields=list(dict.fromkeys(fields+['group_id','group_size','proposed_split','hold_reason']))
    out.mkdir(parents=True,exist_ok=False)
    write(out/'provisional_manifest.csv',proposed,fields);write(out/'held_for_review.csv',held,fields)
    summary={'input_candidates':len(rows),'visual_groups':len(groups),'matched_pairs':pairs,'cross_class_groups':multi,'proposed':len(proposed),'held':len(held),'hold_reasons':dict(Counter(r['hold_reason'] for r in held)),'by_class':{c:dict(Counter(r['proposed_split'] for r in proposed if r['class_id']==c)) for c in sorted({r['class_id'] for r in rows})},'limitations':['All labels unverified. No diagnosis or source/license verification.','Matching handles many flips and right-angle rotations, not all crops, arbitrary rotations or same-plant photos.','Filename markers are heuristics; absence does not prove originality.','One representative per matched group is a conservative provisional choice; held images are not deleted.','Internal holdout is not independently sourced or field verified. Do not use as proof of real-world accuracy.']}
    (out/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2));print(f'Reports: {out}\nNo source images modified.')
if __name__=='__main__':main()
