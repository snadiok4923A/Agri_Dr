"""Read-only validation-error review sheets for KRISIVEDA, run from KRISIVEDA-ML.
Requires Pillow. No automatic relabeling, deletion, training or holdout scoring.
"""
from pathlib import Path
import argparse, csv, random, json, hashlib
from PIL import Image, ImageOps, ImageDraw, ImageFont
BASE=Path('reports/disease_clean_v2')

def read(p):
    with p.open(encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))
def font(n):
    for name in ('arial.ttf','DejaVuSans.ttf'):
        try: return ImageFont.truetype(name,n)
        except OSError: pass
    return ImageFont.load_default()
def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',type=Path,default=BASE/'training_full_gpu_v1')
    p.add_argument('--manifest',type=Path,default=BASE/'grouped_candidates_v1'/'provisional_manifest.csv')
    p.add_argument('--out',type=Path,default=BASE/'targeted_review_v1')
    a=p.parse_args(); out=a.out.resolve()
    if out.exists(): p.error('Output exists; choose a new --out')
    for root in (Path('data').resolve(),Path('models').resolve(),Path('../public').resolve(),a.run.resolve(),a.manifest.resolve().parent):
        if out==root or root in out.parents or out in root.parents: p.error('Use a separate report output directory')
    errors=read(a.run/'validation_errors.csv'); rows=read(a.manifest)
    if not errors: p.error('No validation errors')
    val={r['group_id']:r for r in rows if r['proposed_split']=='validation'}
    if len(val)!=sum(r['proposed_split']=='validation' for r in rows): p.error('Duplicate validation group IDs')
    if len({r['group_id'] for r in errors})!=len(errors): p.error('Duplicate error group IDs')
    for e in errors:
        r=val.get(e['group_id'])
        if not r or any(e[k]!=r[k] for k in ('source','relative_path')) or e['given_label']!=r['class_id']:
            p.error('Error report does not match validation manifest: '+e['group_id'])
    rng=random.Random(42)
    high=sorted([e for e in errors if float(e['confidence'])>=.9],key=lambda e:-float(e['confidence']))
    used={e['group_id'] for e in high}
    def sample_pairs(pairs,limit):
        picked=[]
        for left,right in pairs:
            pool=[e for e in errors if e['given_label']==left and e['predicted_label']==right and e['group_id'] not in used]
            rng.shuffle(pool)
            for e in pool[:limit]: picked.append(e);used.add(e['group_id'])
        return picked
    sheets={
      '01_high_score_errors':high,
      '02_blast_brown_spot':sample_pairs([('leaf_blast','brown_spot'),('brown_spot','leaf_blast'),('leaf_blast','healthy_rice_leaf'),('brown_spot','healthy_rice_leaf')],3),
      '03_narrow_stripe':sample_pairs([('narrow_brown_spot','bacterial_stripe_disease'),('leaf_blast','bacterial_stripe_disease'),('brown_spot','bacterial_stripe_disease'),('bacterial_stripe_disease','leaf_blast')],3),
      '04_hispa_healthy':sample_pairs([('hispa','leaf_roller'),('hispa','healthy_rice_leaf'),('healthy_rice_leaf','hispa')],4),
    }
    out.mkdir(parents=True,exist_ok=False); index=[]
    for name,items in sheets.items():
        if not items: continue
        cw,ch=410,390; cols=3
        img=Image.new('RGB',(cols*cw+20,90+((len(items)+cols-1)//cols)*ch),'white'); d=ImageDraw.Draw(img)
        d.text((12,8),name.replace('_',' ').upper(),font=font(27),fill='#142735')
        d.text((12,46),'Validation errors only - folder labels and predictions are unverified',font=font(17),fill='#43525e')
        for i,e in enumerate(items):
            r=val[e['group_id']]; path=Path(r['absolute_path']); x=10+i%cols*cw; y=80+i//cols*ch
            d.rectangle((x,y,x+cw-10,y+ch-10),outline='#b6c0ca')
            err=''
            try:
                if sha(path)!=r['sha256']: raise ValueError('Source file hash changed')
                with Image.open(path) as src:
                    photo=ImageOps.exif_transpose(src).convert('RGB'); photo.thumbnail((cw-24,260),Image.Resampling.LANCZOS)
                    img.paste(photo,(x+(cw-10-photo.width)//2,y+5+(260-photo.height)//2))
            except (OSError,ValueError) as exc:
                err=str(exc);d.text((x+12,y+100),'IMAGE NOT VERIFIED / UNAVAILABLE',font=font(16),fill='#a32c2c')
            for j,line in enumerate((f'{i+1:02d} | {e["group_id"]} | {e["source"]}', 'Folder: '+e['given_label'], 'Model: '+e['predicted_label'],f'Softmax score: {float(e["confidence"]):.1%}')):
                d.text((x+9,y+270+24*j),line,font=font(16),fill='#182936')
            index.append({'sheet':name,'number':i+1,**e,'image_error':err,'review_decision':'','corrected_label':'','evidence_source':''})
        img.save(out/(name+'.jpg'),quality=94,subsampling=0)
        print(name,len(items),'images')
    with (out/'review_index.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(index[0]));w.writeheader();w.writerows(index)
    summary={'validation_errors':len(errors),'selected':len(index),'read_or_hash_errors':sum(bool(r['image_error']) for r in index),'manifest_sha256_now':sha(a.manifest),'note':'Targeted non-random review, not accuracy estimation. Do not use as independent test after correction. No label changed.'}
    (out/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8');print(json.dumps(summary,indent=2));print('Reports:',out)
if __name__=='__main__': main()
