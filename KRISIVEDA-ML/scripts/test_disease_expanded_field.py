"""Read-only field-image check for the frozen 23-class MobileNetV3 checkpoint.
Run from KRISIVEDA-ML. No training or deployment. New, independent photos only.
Known-class subfolders provide provisional ground truth; root images are unlabeled.
Use unknown/ for verified out-of-scope images. Exact SHA screening is not proof of independence.
"""
from __future__ import annotations
import argparse, csv, hashlib, json
from pathlib import Path
from collections import Counter
import torch
from torch import nn
from torchvision import models, transforms
from PIL import Image
import numpy as np
from train_disease_expanded_pilot import CLASSES, letterbox, write_csv

BASE = Path('reports/disease_clean_v2')
EXT = {'.jpg','.jpeg','.png','.webp','.bmp','.tif','.tiff'}

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()

def load_hashes(audit):
    with audit.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        if 'sha256' not in (reader.fieldnames or []): raise ValueError('Audit SHA256 column missing')
        values={r['sha256'].strip().lower() for r in reader if r.get('sha256')}
    if not values: raise ValueError('Empty audit hash index')
    return values

def label_for(path,root):
    parts=path.relative_to(root).parts
    if len(parts)==1: return ''
    name=parts[0].strip().lower().replace(' ','_').replace('-','_')
    aliases={'healthy':'healthy_rice_leaf','rice_hispa':'hispa','leaf_folders':'leaf_roller','green_leafhoppers':'green_leafhopper','unlabeled':'','unlabelled':''}
    name=aliases.get(name,name)
    if name not in CLASSES+['unknown','']: raise ValueError(f'Unknown folder {parts[0]!r}; use a canonical class, unknown, or unlabeled')
    return name

def summarize(rows):
    eligible=[r for r in rows if r['status']=='ok']
    known=[r for r in eligible if r['given_label'] in CLASSES]
    unknown=[r for r in eligible if r['given_label']=='unknown']
    def acc(items): return sum(r['given_label']==r['top1'] for r in items)/len(items) if items else None
    by={c:{'n':len(items),'correct':sum(r['top1']==c for r in items),'accuracy':acc(items)} for c in CLASSES if (items:=[r for r in known if r['given_label']==c])}
    # Illustrative operating points only; never select production threshold from this test.
    coverage=[]
    for t in (.6,.8,.9):
        accepted=[r for r in known if r['top1_score']>=t]
        coverage.append({'illustrative_threshold':t,'known_accepted':len(accepted),'known_coverage':len(accepted)/len(known) if known else None,'known_accepted_accuracy':acc(accepted),'unknown_accepted':sum(r['top1_score']>=t for r in unknown),'unknown_total':len(unknown)})
    return {'status_counts':dict(Counter(r['status'] for r in rows)),'known_labeled_count':len(known),'known_top1_accuracy':acc(known),'known_top3_accuracy':sum(r['given_label'] in [r['top1'],r['top2'],r['top3']] for r in known)/len(known) if known else None,'unlabeled_count':sum(not r['given_label'] for r in eligible),'unknown_count':len(unknown),'by_class':by,'illustrative_thresholds_not_for_tuning':coverage}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--images',type=Path,default=Path('data/field_test'))
    p.add_argument('--run',type=Path,default=BASE/'training_full_gpu_v1')
    p.add_argument('--audit',type=Path,default=BASE/'expanded_audit_v1/all_images.csv')
    p.add_argument('--out',type=Path,default=BASE/'field_test_v1')
    p.add_argument('--device',choices=['cuda','cpu'],default='cuda')
    a=p.parse_args(); root=a.images.resolve();out=a.out.resolve();run=a.run.resolve()
    if not root.is_dir(): p.error(f'Images folder not found: {root}')
    if BASE.resolve() not in out.parents or out.exists(): p.error('Choose a new output folder inside reports/disease_clean_v2')
    if out==root or out in root.parents or root in out.parents or out in run.parents or run in out.parents: p.error('Output overlaps input or run')
    paths=sorted(x for x in root.rglob('*') if x.is_file() and x.suffix.lower() in EXT)
    if not paths: p.error('No images found')
    labels=[label_for(x,root) for x in paths]
    if a.device=='cuda' and not torch.cuda.is_available():p.error('CUDA unavailable; activate original GPU environment')
    audit_hashes=load_hashes(a.audit); ckpath=run/'best_pilot.pt'
    ck=torch.load(ckpath,map_location='cpu',weights_only=True)
    if ck['class_order']!=CLASSES or ck['config']['model']!='mobilenet_v3_small':p.error('Unexpected model/class order')
    model=models.mobilenet_v3_small(weights=None);model.classifier[-1]=nn.Linear(model.classifier[-1].in_features,len(CLASSES))
    model.load_state_dict(ck['state_dict'],strict=True);model.to(a.device).eval()
    tf=transforms.Compose([transforms.ToTensor(),transforms.Normalize((.485,.456,.406),(.229,.224,.225))]);rows=[];seen=set()
    fields=['relative_path','given_label','sha256','status','top1','top1_score','top2','top2_score','top3','top3_score','error']
    with torch.inference_mode():
        for i,(path,label) in enumerate(zip(paths,labels),1):
            r=dict.fromkeys(fields,'');r.update(relative_path=path.relative_to(root).as_posix(),given_label=label)
            try:
                h=sha(path);r['sha256']=h
                if h in audit_hashes:r['status']='exact_match_original_dataset'
                elif h in seen:r['status']='exact_duplicate_field_set'
                else:
                    with Image.open(path) as im:x=tf(letterbox(im))
                    scores,idx=model(x.unsqueeze(0).to(a.device)).softmax(1).cpu().topk(3,dim=1)
                    for k,(v,j) in enumerate(zip(scores[0].tolist(),idx[0].tolist()),1):r[f'top{k}']=CLASSES[j];r[f'top{k}_score']=float(v)
                    r['status']='ok';seen.add(h)
            except (OSError,ValueError) as e:r['status']='read_error';r['error']=str(e)
            rows.append(r)
            print(f'{i}/{len(paths)} {r["relative_path"]} -> {r["top1"] or r["status"]} {r["top1_score"]:.3f}' if r['status']=='ok' else f'{i}/{len(paths)} {r["relative_path"]} -> {r["status"]}',flush=True)
    result=summarize(rows);result.update(checkpoint_sha256=sha(ckpath),audit_sha256=sha(a.audit),limitations=['Labels depend on user supplied folders; use expert-confirmed labels for meaningful accuracy.','Exact file hash only; transformed copies and same-plant photos may still match training sources.','Softmax score is not calibrated confidence or an unknown-image detector.','Do not use this field set for tuning and then report it as independent.'])
    out.mkdir(parents=True,exist_ok=False);write_csv(out/'field_predictions.csv',rows,fields);(out/'field_summary.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2));print('Reports:',out);print('No training, source image modification or deployment.')
if __name__=='__main__':main()
