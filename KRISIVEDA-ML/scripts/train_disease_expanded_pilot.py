"""Provisional 23-class diagnostic experiment; NOT a verified production model.
Run from KRISIVEDA-ML. Requires torch, torchvision, Pillow, numpy.
Reads grouped manifest; never trains on or scores internal_holdout.
"""
from __future__ import annotations
import argparse, csv, json, random, math
from collections import Counter, defaultdict
from pathlib import Path
import numpy as np
import torch
from torch import nn
from torch.utils.data import Dataset, DataLoader
from torchvision import models, transforms
from PIL import Image, ImageOps

CLASSES = '''bacterial_leaf_blight bacterial_leaf_streak bacterial_panicle_blight bacterial_stripe_disease brown_spot dead_heart downy_mildew healthy_rice_leaf hispa leaf_blast leaf_smut leaf_roller tungro white_stem_borer yellow_stem_borer brown_planthopper green_leafhopper leaf_scald narrow_brown_spot neck_blast rice_bug sheath_blight whorl_maggot'''.split()
LABELS = {c:i for i,c in enumerate(CLASSES)}
SPLITS = {'train','validation','internal_holdout'}

def load_manifest(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        rows=list(csv.DictReader(f))
    if not rows: raise ValueError('Empty manifest')
    groups=set(); hashes=set(); paths=set(); out=defaultdict(list)
    for r in rows:
        if r['status']!='candidate_unverified' or r['class_id'] not in LABELS or r['proposed_split'] not in SPLITS:
            raise ValueError('Unexpected class, status or split: '+str(r))
        p=Path(r['absolute_path']).resolve(); g=r['group_id']; h=r['sha256']
        if not g or not h or g in groups or h in hashes or p in paths:
            raise ValueError('Missing or repeated group/hash/path: '+str(p))
        if not p.is_file(): raise ValueError('Missing image: '+str(p))
        groups.add(g); hashes.add(h); paths.add(p); out[r['proposed_split']].append(r)
    for split in SPLITS:
        missing=set(CLASSES)-{r['class_id'] for r in out[split]}
        if missing: raise ValueError(f'{split} missing classes: {sorted(missing)}')
    return out

def cap_train(rows, cap, seed):
    rng=random.Random(seed); grouped=defaultdict(list)
    for r in rows: grouped[r['class_id']].append(r)
    result=[]
    for c in CLASSES:
        a=grouped[c][:]; rng.shuffle(a); result.extend(a[:cap] if cap else a)
    return result

def letterbox(im):
    im=ImageOps.exif_transpose(im).convert('RGBA')
    bg=Image.new('RGBA',im.size,(124,116,104,255)); bg.alpha_composite(im)
    im=ImageOps.contain(bg.convert('RGB'),(224,224),Image.Resampling.BILINEAR)
    out=Image.new('RGB',(224,224),(124,116,104)); out.paste(im,((224-im.width)//2,(224-im.height)//2))
    return out

class RiceDataset(Dataset):
    def __init__(self,rows,train=False):
        self.rows=rows
        ops=[transforms.RandomHorizontalFlip(p=0.5),transforms.RandomRotation(8,interpolation=transforms.InterpolationMode.BILINEAR,fill=(124,116,104))] if train else []
        self.tf=transforms.Compose(ops+[transforms.ToTensor(),transforms.Normalize((.485,.456,.406),(.229,.224,.225))])
    def __len__(self): return len(self.rows)
    def __getitem__(self,i):
        r=self.rows[i]
        with Image.open(r['absolute_path']) as im: x=self.tf(letterbox(im))
        return x,LABELS[r['class_id']],i

def metrics(cm):
    tp=np.diag(cm); support=cm.sum(1); predicted=cm.sum(0)
    precision=np.divide(tp,predicted,out=np.zeros(len(CLASSES),float),where=predicted>0)
    recall=np.divide(tp,support,out=np.zeros(len(CLASSES),float),where=support>0)
    f1=np.divide(2*precision*recall,precision+recall,out=np.zeros(len(CLASSES),float),where=precision+recall>0)
    return {'accuracy':float(tp.sum()/max(1,cm.sum())),'macro_f1':float(f1.mean()),'per_class':{c:{'support':int(support[i]),'precision':float(precision[i]),'recall':float(recall[i]),'f1':float(f1[i])} for i,c in enumerate(CLASSES)}}

def evaluate(model,loader,device):
    model.eval(); cm=np.zeros((len(CLASSES),len(CLASSES)),np.int64); errors=[]
    with torch.inference_mode():
        for x,y,idx in loader:
            logits=model(x.to(device)); probs=logits.softmax(1).cpu(); conf,pred=probs.max(1)
            np.add.at(cm,(y.numpy(),pred.numpy()),1)
            for a,b,k,score in zip(y.tolist(),pred.tolist(),idx.tolist(),conf.tolist()):
                if a!=b:
                    r=loader.dataset.rows[k];errors.append({'source':r['source'],'relative_path':r['relative_path'],'given_label':CLASSES[a],'predicted_label':CLASSES[b],'confidence':round(score,6),'group_id':r['group_id']})
    return metrics(cm),cm,errors

def write_csv(path,rows,fields):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest',type=Path,default=Path('reports/disease_clean_v2/grouped_candidates_v1/provisional_manifest.csv'))
    p.add_argument('--out',type=Path,default=Path('reports/disease_clean_v2/training_pilot_v1'))
    p.add_argument('--epochs',type=int,default=3);p.add_argument('--batch-size',type=int,default=32)
    p.add_argument('--max-train-per-class',type=int,default=350,help='0 uses all train entries')
    p.add_argument('--workers',type=int,default=0);p.add_argument('--threads',type=int,default=4)
    p.add_argument('--seed',type=int,default=42);p.add_argument('--device',choices=['cpu','cuda'],default='cpu')
    p.add_argument('--no-pretrained',action='store_true',help='Random initialization, for software smoke tests only')
    args=p.parse_args();out=args.out.resolve()
    if min(args.epochs,args.batch_size,args.threads)<1 or min(args.workers,args.max_train_per_class)<0:p.error('Invalid numeric options')
    if out.exists():p.error('Output already exists; choose a new --out')
    for forbidden in (Path('data').resolve(),Path('models').resolve(),Path('../public').resolve(),args.manifest.resolve().parent):
        if out==forbidden or forbidden in out.parents or out in forbidden.parents:p.error('Output must be in a separate report directory')
    rows=load_manifest(args.manifest)
    for rr in rows.values():
        for r in rr:
            if out in Path(r['absolute_path']).resolve().parents:p.error('Output overlaps input data')
    random.seed(args.seed);np.random.seed(args.seed);torch.manual_seed(args.seed);torch.set_num_threads(args.threads)
    if args.device=='cuda' and not torch.cuda.is_available():p.error('CUDA unavailable')
    device=torch.device(args.device)
    tr=cap_train(rows['train'],args.max_train_per_class,args.seed); va=rows['validation']; counts=Counter(r['class_id'] for r in tr)
    print(f'Train {len(tr):,} | Validation {len(va):,} | Internal holdout untouched {len(rows["internal_holdout"]):,} | Device {device}',flush=True)
    weights=None if args.no_pretrained else models.MobileNet_V3_Small_Weights.DEFAULT
    model=models.mobilenet_v3_small(weights=weights)
    model.classifier[-1]=nn.Linear(model.classifier[-1].in_features,len(CLASSES));model.to(device)
    # Keep frozen blocks in eval mode (including their BatchNorm statistics).
    for param in model.features.parameters():param.requires_grad=False
    weight=torch.tensor([1/math.sqrt(counts[c]) for c in CLASSES],dtype=torch.float32,device=device);weight/=weight.mean()
    criterion=nn.CrossEntropyLoss(weight=weight,label_smoothing=.05)
    train=DataLoader(RiceDataset(tr,True),batch_size=args.batch_size,shuffle=True,num_workers=args.workers,generator=torch.Generator().manual_seed(args.seed))
    val=DataLoader(RiceDataset(va),batch_size=args.batch_size,shuffle=False,num_workers=args.workers)
    out.mkdir(parents=True,exist_ok=False)
    config={'classes':CLASSES,'model':'mobilenet_v3_small','initialization':'random_smoke_only' if args.no_pretrained else str(weights),'manifest':str(args.manifest.resolve()),'train_count':len(tr),'validation_count':len(va),'untouched_internal_holdout_count':len(rows['internal_holdout']),'train_class_counts':dict(counts),'preprocessing':'EXIF transpose, alpha composite, aspect-preserving 224 letterbox RGB(124,116,104), ImageNet normalization','epochs':args.epochs,'seed':args.seed,'label_status':'unverified','deployment':'not approved'}
    (out/'config.json').write_text(json.dumps(config,indent=2),encoding='utf-8')
    write_csv(out/'pilot_train_rows.csv',tr,list(tr[0]))
    best=-1.;history=[]
    for ep in range(1,args.epochs+1):
        if ep==1:opt=torch.optim.AdamW(model.classifier.parameters(),lr=.001,weight_decay=.0001)
        elif ep==2:
            for param in model.features[-3:].parameters():param.requires_grad=True
            opt=torch.optim.AdamW([{'params':model.features[-3:].parameters(),'lr':.0001},{'params':model.classifier.parameters(),'lr':.0004}],weight_decay=.0001)
        model.train();model.features.eval()
        if ep>=2:model.features[-3:].train()
        total_loss=0.;n=0
        for step,(x,y,_) in enumerate(train,1):
            x=x.to(device);y=y.to(device);opt.zero_grad(set_to_none=True);loss=criterion(model(x),y)
            loss.backward();opt.step();total_loss+=loss.item()*len(y);n+=len(y)
            if step%50==0:print(f'Epoch {ep} batch {step}/{len(train)}',flush=True)
        m,cm,errors=evaluate(model,val,device);entry={'epoch':ep,'train_loss':total_loss/max(1,n),'val_accuracy':m['accuracy'],'val_macro_f1':m['macro_f1']};history.append(entry)
        print(json.dumps(entry),flush=True)
        (out/'history.json').write_text(json.dumps(history,indent=2),encoding='utf-8')
        if m['macro_f1']>best:
            best=m['macro_f1'];m['epoch']=ep
            torch.save({'state_dict':model.state_dict(),'class_order':CLASSES,'config':config},out/'best_pilot.pt')
            (out/'validation_metrics.json').write_text(json.dumps(m,indent=2),encoding='utf-8')
            write_csv(out/'validation_errors.csv',errors,['source','relative_path','given_label','predicted_label','confidence','group_id'])
            write_csv(out/'confusion_matrix.csv',[{'given_label':c,**{k:int(cm[i,j]) for j,k in enumerate(CLASSES)}} for i,c in enumerate(CLASSES)],['given_label']+CLASSES)
    print('Best validation macro-F1:',round(best,4));print('Reports:',out)
    print('PROVISIONAL ONLY: labels unverified; holdout not scored; no source image or production model changed.')
if __name__=='__main__':main()
