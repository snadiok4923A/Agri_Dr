"""Read-only visual label screening for the expanded KRISIVEDA audit.
Uses ImageNet ResNet18 embeddings; similarity is not a diagnosis or probability.
No source image, audit, model, or taxonomy is modified.
"""
from __future__ import annotations
import argparse, csv, html, json, random
from collections import Counter, defaultdict
from pathlib import Path
import torch
import torch.nn.functional as F
from PIL import Image, ImageOps
from torchvision.models import resnet18, ResNet18_Weights

DEFAULT = Path('reports/disease_clean_v2/expanded_audit_v1')
FIELDS = ['source','relative_path','absolute_path','folder','class_id','status','flags','sha256']

def load_rows(manifest):
    with manifest.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        missing=set(FIELDS)-set(reader.fieldnames or [])
        if missing: raise ValueError(f'Missing manifest columns: {sorted(missing)}')
        rows=[r for r in reader if r['class_id'] and r['status'] in ('candidate_unverified','quarantine') and r['sha256']]
    # One embedding per byte-identical image is sufficient. Preserve class conflicts
    # as separate entries so each recorded label can be inspected; exclude same hash
    # from the reference comparison regardless of label.
    unique={}
    for r in sorted(rows,key=lambda r:r['status']!='candidate_unverified'):
        unique.setdefault((r['class_id'],r['sha256']),r)
    return list(unique.values())

def embed(rows, model, transform, batch_size, device):
    feats=[]; valid=[]; errors=[]
    model.eval()
    with torch.inference_mode():
        for start in range(0,len(rows),batch_size):
            batch=[]; keep=[]
            for r in rows[start:start+batch_size]:
                try:
                    with Image.open(r['absolute_path']) as im:
                        im=ImageOps.exif_transpose(im).convert('RGB')
                        batch.append(transform(im)); keep.append(r)
                except Exception as e: errors.append({**r,'error':str(e)})
            if batch:
                z=model(torch.stack(batch).to(device)).float()
                feats.append(F.normalize(z,dim=1).cpu());valid.extend(keep)
            if (start//batch_size)%20==0 or start+batch_size>=len(rows):
                print(f'Embedded {min(start+batch_size,len(rows)):,}/{len(rows):,}',flush=True)
    if not feats: raise ValueError('No readable images for embedding')
    return valid,torch.cat(feats),errors

def screen(rows, feats, per_source=100, batch=256, seed=42, margin_threshold=.03, min_similarity=.55):
    rng=random.Random(seed); buckets=defaultdict(list)
    for i,r in enumerate(rows):
        if r['status']=='candidate_unverified': buckets[(r['class_id'],r['source'])].append(i)
    gallery=defaultdict(list)
    for (label,source),ids in sorted(buckets.items()):
        gallery[label].extend(rng.sample(ids,min(len(ids),per_source)))
    classes=sorted(gallery)
    if len(classes)<2: raise ValueError('Need candidate reference images from at least two classes')
    hashes={h:i for i,h in enumerate(sorted({r['sha256'] for r in rows}))}
    hash_ids=torch.tensor([hashes[r['sha256']] for r in rows]); out=[]
    for start in range(0,len(rows),batch):
        stop=min(start+batch,len(rows)); q=feats[start:stop]; qh=hash_ids[start:stop]
        scores=[]; nearest=[]
        for c in classes:
            ix=torch.tensor(gallery[c]); sim=q @ feats[ix].T
            sim.masked_fill_(qh[:,None]==hash_ids[ix][None,:],float('-inf'))
            vals,inds=sim.topk(min(3,len(ix)),dim=1)
            finite=vals.isfinite(); means=vals.masked_fill(~finite,0).sum(1)/finite.sum(1).clamp_min(1)
            # Require at least two independent exact hashes, not a sole neighbour.
            means.masked_fill_(finite.sum(1)<2,float('-inf'))
            scores.append(means); nearest.append(ix[inds[:,0]])
        S=torch.stack(scores,dim=1); N=torch.stack(nearest,dim=1)
        for j,r in enumerate(rows[start:stop]):
            own=classes.index(r['class_id']) if r['class_id'] in classes else None
            alt=S[j].clone()
            if own is not None: alt[own]=float('-inf')
            ai=int(alt.argmax()); a=float(alt[ai]); o=float(S[j,own]) if own is not None else float('-inf')
            gap=a-o if a!=float('-inf') and o!=float('-inf') else None
            label='no_reference' if gap is None else 'possible_label_issue' if gap>=margin_threshold else 'low_visual_similarity' if max(a,o)<min_similarity else 'no_strong_disagreement'
            ref=rows[int(N[j,ai])] if a!=float('-inf') else None
            ownref=rows[int(N[j,own])] if own is not None and o!=float('-inf') else None
            out.append({**{k:r[k] for k in FIELDS},'visual_flag':label,'alternative_class':classes[ai] if ref else '', 'own_similarity':round(o,5) if o!=float('-inf') else '', 'alternative_similarity':round(a,5) if ref else '', 'margin':round(gap,5) if gap is not None else '', 'alternative_example':ref['absolute_path'] if ref else '', 'own_example':ownref['absolute_path'] if ownref else '', 'review_decision':'','corrected_class':''})
        if start% (batch*20)==0 or stop==len(rows): print(f'Compared {stop:,}/{len(rows):,}',flush=True)
    return out,{c:len(gallery[c]) for c in classes}

def write_csv(path,rows,fields):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rows)

def review_html(path, rows, per_class=12):
    e=html.escape; groups=defaultdict(list)
    for r in rows: groups[r['class_id']].append(r)
    def image(p,label):
        if not p:return '<div>Unavailable</div>'
        uri=e(Path(p).resolve().as_uri(),quote=True)
        return f'<div><a href="{uri}" target="_blank"><img loading="lazy" src="{uri}"></a><small>{e(label)}</small></div>'
    parts=['<!doctype html><meta charset="utf-8"><title>KRISIVEDA label screening</title><style>body{font:15px system-ui;margin:24px;color:#202020;background:#fafafa}section{border:1px solid #ddd;background:white;padding:12px;margin:12px 0;border-radius:8px}.pics{display:flex;gap:12px}.pics div{width:31%}img{width:100%;height:175px;object-fit:contain;background:#eee}small{display:block;overflow-wrap:anywhere}h2{margin-top:30px}</style><h1>Visual label screening — review only</h1><p>Generic ImageNet similarity, not disease diagnosis. Original labels and quarantine status are unchanged. This page is a sample; see visual_screening.csv for all scored rows. Review using trusted source labels or expert guidance.</p>']
    rng=random.Random(42)
    for label,items in sorted(groups.items()):
        flagged=[r for r in items if r['visual_flag']=='possible_label_issue']
        flagged.sort(key=lambda r:float(r['margin']),reverse=True)
        remaining=[r for r in items if r['visual_flag']!='possible_label_issue']
        sample=flagged[:per_class]+rng.sample(remaining,min(4,len(remaining)))
        parts.append(f'<h2>{e(label)} — {len(flagged)} visual disagreements / {len(items)} screened</h2>')
        for r in sample:
            parts.append(f'<section><b>{e(r["visual_flag"])} | {e(r["status"])} | margin {e(str(r["margin"]))}</b><p>{e(r["source"]+"/"+r["relative_path"])}<br>{e(r["flags"])}</p><div class="pics">'+image(r['absolute_path'],'Image under review: '+label)+image(r['own_example'],'Same-label example')+image(r['alternative_example'],'Other-label example: '+r['alternative_class'])+'</div></section>')
    path.write_text('\n'.join(parts),encoding='utf-8')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--audit',type=Path,default=DEFAULT)
    p.add_argument('--out',type=Path,default=Path('reports/disease_clean_v2/visual_label_audit_v1'))
    p.add_argument('--batch-size',type=int,default=32);p.add_argument('--threads',type=int,default=4)
    p.add_argument('--gallery-per-source',type=int,default=100);p.add_argument('--device',choices=['auto','cpu','cuda'],default='auto')
    p.add_argument('--pilot-per-class',type=int,default=0,help='0 screens all; positive caps each class for a pilot')
    a=p.parse_args();out=a.out.resolve()
    if out.exists():p.error('Output already exists; choose a new --out path')
    if min(a.batch_size,a.threads,a.gallery_per_source)<1 or a.pilot_per_class<0:p.error('Invalid numeric option')
    meta=json.loads((a.audit/'summary.json').read_text(encoding='utf-8-sig'))
    for root in (Path(meta['old_root']).resolve(),Path(meta['new_root']).resolve(),a.audit.resolve()):
        if out==root or root in out.parents or out in root.parents:p.error('Output must be separate from data and original audit')
    rows=load_rows(a.audit/'all_images.csv')
    if a.pilot_per_class:
        rng=random.Random(42); g=defaultdict(list)
        for r in rows:g[(r['class_id'],r['status'])].append(r)
        rows=[r for _,rs in sorted(g.items()) for r in rng.sample(rs,min(a.pilot_per_class,len(rs)))]
    torch.set_num_threads(a.threads)
    device=('cuda' if torch.cuda.is_available() else 'cpu') if a.device=='auto' else a.device
    print(f'Visual screening: {len(rows):,} unique label/hash entries | device={device}',flush=True)
    weights=ResNet18_Weights.DEFAULT;model=resnet18(weights=weights);model.fc=torch.nn.Identity();model.to(device)
    valid,feats,errors=embed(rows,model,weights.transforms(),a.batch_size,device)
    scored,gallery=screen(valid,feats,per_source=a.gallery_per_source)
    out.mkdir(parents=True,exist_ok=False)
    fields=FIELDS+['visual_flag','alternative_class','own_similarity','alternative_similarity','margin','alternative_example','own_example','review_decision','corrected_class']
    write_csv(out/'visual_screening.csv',scored,fields)
    flagged=[r for r in scored if r['visual_flag'] in ('possible_label_issue','low_visual_similarity','no_reference')]
    write_csv(out/'review_priority.csv',flagged,fields);write_csv(out/'read_errors.csv',errors,FIELDS+['error'])
    review_html(out/'review.html',scored)
    summary={'screened':len(scored),'read_errors':len(errors),'flags':dict(Counter(r['visual_flag'] for r in scored)),'by_class':{c:dict(Counter(r['visual_flag'] for r in scored if r['class_id']==c)) for c in sorted(gallery)},'gallery_sizes':gallery,'pilot_per_class_and_status':a.pilot_per_class,'model':'ImageNet ResNet18 (generic visual embedding)','limitations':['Folder labels remain unverified. Similarity is not disease confidence.','Reference images are also unverified and may share near duplicates or source bias.','Same SHA256 is excluded from reference comparisons; near duplicates may remain.','Unmapped Stemz_Borer images are not screened; original quarantine is unchanged.','No image, label or model modified.']}
    (out/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8');print(json.dumps(summary,indent=2));print(f'Reports: {out}')
if __name__=='__main__':main()
