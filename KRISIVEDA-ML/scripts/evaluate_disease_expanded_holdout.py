"""Evaluate the frozen expanded disease checkpoint once on the internal holdout.
Run from KRISIVEDA-ML alongside train_disease_expanded_pilot.py.
No training, label changes, source image changes or deployment.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
from pathlib import Path
import torch
from torch import nn
from torch.utils.data import DataLoader
from torchvision import models
from train_disease_expanded_pilot import CLASSES, RiceDataset, load_manifest, evaluate, write_csv

BASE = Path('reports/disease_clean_v2')

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run', type=Path, default=BASE/'training_full_gpu_v1')
    p.add_argument('--out', type=Path, default=BASE/'holdout_full_gpu_v1')
    p.add_argument('--device', choices=['cpu','cuda'], default='cuda')
    p.add_argument('--batch-size', type=int, default=32)
    p.add_argument('--workers', type=int, default=2)
    a=p.parse_args()
    if a.batch_size<1 or a.workers<0: p.error('Invalid batch size or workers')
    if a.device=='cuda' and not torch.cuda.is_available(): p.error('CUDA unavailable; activate GPU environment')
    out=a.out.resolve(); allowed=BASE.resolve()
    if allowed not in out.parents or out.exists(): p.error('Use a new output folder inside reports/disease_clean_v2')
    run=a.run.resolve()
    if out in run.parents or run in out.parents: p.error('Output overlaps training run')
    config=json.loads((run/'config.json').read_text(encoding='utf-8'))
    checkpoint=run/'best_pilot.pt'
    ck=torch.load(checkpoint,map_location='cpu',weights_only=True)
    if ck['class_order']!=CLASSES or ck['config']!=config or config['model']!='mobilenet_v3_small':
        p.error('Checkpoint/config/class mismatch')
    manifest=Path(config['manifest'])
    splits=load_manifest(manifest)
    with (run/'pilot_train_rows.csv').open(encoding='utf-8-sig',newline='') as f: trained=list(csv.DictReader(f))
    def key(r): return (r['group_id'],r['sha256'],str(Path(r['absolute_path']).resolve()),r['class_id'],r['proposed_split'])
    train_keys={key(r) for r in trained}; manifest_train={key(r) for r in splits['train']}
    if len(train_keys)!=len(trained) or len(trained)!=config['train_count'] or not train_keys<=manifest_train:
        p.error('Training manifest mismatch; stop')
    hold=splits['internal_holdout']
    if len(hold)!=config['untouched_internal_holdout_count'] or len(splits['validation'])!=config['validation_count']:
        p.error('Split counts differ from training config; stop')
    # load_manifest already requires unique hashes, groups and paths across all splits.
    model=models.mobilenet_v3_small(weights=None)
    model.classifier[-1]=nn.Linear(model.classifier[-1].in_features,len(CLASSES))
    model.load_state_dict(ck['state_dict'],strict=True);model.to(a.device)
    torch.set_num_threads(4)
    loader=DataLoader(RiceDataset(hold),batch_size=a.batch_size,shuffle=False,num_workers=a.workers)
    print(f'Frozen checkpoint: {checkpoint}\nInternal holdout: {len(hold):,} | Device {a.device}',flush=True)
    result,cm,errors=evaluate(model,loader,a.device)
    result.update({'images':len(hold),'correct':int(cm.trace()),'incorrect':len(errors),
        'checkpoint':str(checkpoint),'checkpoint_sha256':hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
        'manifest_sha256_at_evaluation':hashlib.sha256(manifest.read_bytes()).hexdigest(),
        'limitations':['Folder labels remain unverified; this is not field accuracy.',
            'Original source/plant identifiers are unavailable; residual leakage is possible.',
            'Training did not record a manifest hash, so original validation/holdout membership cannot be proven unchanged.',
            'Do not use holdout results for tuning and then report the same holdout as independent.']})
    out.mkdir(parents=True,exist_ok=False)
    (out/'holdout_metrics.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    write_csv(out/'holdout_confusion_matrix.csv',[{'given_label':c,**{k:int(cm[i,j]) for j,k in enumerate(CLASSES)}} for i,c in enumerate(CLASSES)],['given_label']+CLASSES)
    write_csv(out/'holdout_errors.csv',errors,['source','relative_path','given_label','predicted_label','confidence','group_id'])
    print(json.dumps(result,indent=2));print('Reports:',out)
    print('No training, source image changes or deployment performed.')

if __name__=='__main__': main()
