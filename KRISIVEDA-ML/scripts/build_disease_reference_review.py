"""Read-only contact sheets for selected classes, using the two matched pilots.
Samples are for review, not verified references or a measure of accuracy.
Run from KRISIVEDA-ML. Requires Pillow, already used by the earlier scripts.
"""
from pathlib import Path
import argparse, csv, random, json
from PIL import Image, ImageOps, ImageDraw, ImageFont

BASE=Path('reports/disease_clean_v2')
DEFAULT_CLASSES=['leaf_blast','bacterial_leaf_blight','brown_spot','dead_heart']

def read(path):
    with path.open(encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))

def key(r): return r['class_id'],r['sha256']

def font(size):
    for name in ('arial.ttf','DejaVuSans.ttf'):
        try: return ImageFont.truetype(name,size)
        except OSError: pass
    return ImageFont.load_default()

def choose(label, all_rows, a, b):
    rng=random.Random('reference-review-v1:'+label)
    used=set(); picked=[]
    for source in ('old','new'):
        pool=[r for r in all_rows if r['class_id']==label and r['source']==source and r['status']=='candidate_unverified' and r['sha256']]
        rng.shuffle(pool)
        count=0
        for r in pool:
            if r['sha256'] in used: continue
            used.add(r['sha256']); picked.append((source+' random candidate',r)); count+=1
            if count==4: break
    flagged=[r for k,r in b.items() if k[0]==label and k in a and a[k]['visual_flag']=='possible_label_issue' and r['visual_flag']=='possible_label_issue']
    # Prefer diversity of source, then fill from the remaining flagged pool.
    for source in ('old','new','any'):
        limit=2 if source!='any' else 4
        count=0
        for r in sorted(flagged,key=lambda r:float(r['margin'] or 0),reverse=True):
            if (source!='any' and r['source']!=source) or r['sha256'] in used: continue
            if sum(t=='both methods flagged' for t,_ in picked)>=4: break
            used.add(r['sha256']); picked.append(('both methods flagged',r)); count+=1
            if count>=limit: break
    return picked

def render(label,items,out):
    cw,ch=390,330; cols=3; rows=max(1,(len(items)+cols-1)//cols)
    canvas=Image.new('RGB',(cols*cw+24,rows*ch+96),'white'); draw=ImageDraw.Draw(canvas)
    draw.text((14,10),label.replace('_',' ').upper(),font=font(25),fill='#152638')
    draw.text((14,46),'Random candidates and flagged samples — labels not verified',font=font(17),fill='#48525b')
    index=[]
    for i,(group,r) in enumerate(items,1):
        x=12+(i-1)%cols*cw; y=80+(i-1)//cols*ch
        draw.rectangle((x,y,x+cw-10,y+ch-10),outline='#c7c7c7',width=1)
        try:
            with Image.open(r['absolute_path']) as im:
                im=ImageOps.exif_transpose(im).convert('RGB'); im.thumbnail((cw-26,235),Image.Resampling.LANCZOS)
                canvas.paste(im,(x+(cw-10-im.width)//2,y+6+(235-im.height)//2))
            error=''
        except Exception as exc:
            error=str(exc); draw.text((x+12,y+95),'IMAGE UNAVAILABLE',font=font(19),fill='#a62b2b')
        draw.text((x+8,y+248),f'{i:02d} | {group}',font=font(16),fill='#172533')
        name=Path(r['relative_path']).name
        draw.text((x+8,y+272),r['source']+' / '+name[:39],font=font(14),fill='#35434c')
        draw.text((x+8,y+292),'Original status: '+r['status'],font=font(13),fill='#35434c')
        index.append({'sheet':label,'number':i,'sample_type':group,**{k:r.get(k,'') for k in ('source','relative_path','absolute_path','class_id','sha256','status','flags')},'image_error':error,'verified_label':'','evidence_source':''})
    canvas.save(out/(label+'.jpg'),quality=92,subsampling=0)
    return index

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path,default=BASE/'reference_review_v1');p.add_argument('--classes',nargs='+',default=DEFAULT_CLASSES);args=p.parse_args()
    if args.out.exists(): p.error('Output folder already exists; choose a new --out')
    for label in args.classes:
        if not label or not all(c.isascii() and (c.isalnum() or c=='_') for c in label): p.error('Invalid class name')
    audit=BASE/'expanded_audit_v1'; meta=json.loads((audit/'summary.json').read_text(encoding='utf-8-sig'))
    out=args.out.resolve()
    for src in (Path(meta['old_root']).resolve(),Path(meta['new_root']).resolve(),audit.resolve()):
        if src==out or src in out.parents or out in src.parents: p.error('Output must be separate from source data and audit')
    all_rows=read(audit/'all_images.csv')
    a={key(r):r for r in read(BASE/'visual_label_pilot_v1'/'visual_screening.csv')}
    b={key(r):r for r in read(BASE/'visual_label_foreground_pilot_v1'/'visual_screening.csv')}
    if not a or a.keys()!=b.keys(): p.error('Pilot keys do not match; check input reports')
    selections={label:choose(label,all_rows,a,b) for label in args.classes}
    if any(not x for x in selections.values()): p.error('One or more selected classes have no samples')
    out.mkdir(parents=True,exist_ok=False); index=[]
    for label,items in selections.items():
        index.extend(render(label,items,out)); print(label, len(items), 'samples')
    with (out/'review_index.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(index[0]));w.writeheader();w.writerows(index)
    print('Image read errors:',sum(bool(r['image_error']) for r in index));print('Reports:',out);print('No source images, labels or models modified.')
if __name__=='__main__':main()
