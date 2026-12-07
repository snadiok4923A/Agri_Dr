"""Read-only first-pass dataset cleaner. Run with --help for options.
Requires Pillow and NumPy. No model inference, file deletion or relabeling.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np
from PIL import Image, ImageOps

CLASSES = 'bacterial_leaf_blight bacterial_leaf_streak bacterial_panicle_blight bacterial_stripe_disease brown_spot dead_heart downy_mildew healthy_rice_leaf hispa leaf_blast leaf_smut leaf_roller tungro white_stem_borer yellow_stem_borer'.split()
NEW_CLASSES = 'brown_planthopper green_leafhopper leaf_scald narrow_brown_spot neck_blast rice_bug sheath_blight whorl_maggot'.split()
CLASSES += NEW_CLASSES
PENDING_FOLDERS = {'stemz_borer', 'stem_borer', 'stem_borers'}
ALIASES = dict(leaf_folders='leaf_roller', leaf_folder='leaf_roller', green_leafhoppers='green_leafhopper', brown_plant_hopper='brown_planthopper', healthy='healthy_rice_leaf', healthy_leaf='healthy_rice_leaf', leafblast='leaf_blast', leaf_blight='bacterial_leaf_blight', brownspot='brown_spot', leafsmut='leaf_smut', rice_hispa='hispa', rice_tungro='tungro', deadheart='dead_heart', wsb='white_stem_borer', ysb='yellow_stem_borer', leafroller='leaf_roller', downy_mildew_rice='downy_mildew')
EXTS = {'.jpg','.jpeg','.png','.bmp','.webp','.tif','.tiff'}

def normalize(s):
    return re.sub(r'[^a-z0-9]+','_',s.lower()).strip('_')

def canonical(s):
    s = normalize(s)
    s = ALIASES.get(s,s)
    return s if s in CLASSES else ''

def probe(task):
    source,root,p = task
    rel=p.relative_to(root)
    folder=rel.parts[0] if len(rel.parts)>1 else ''
    r=dict(source=source,relative_path=rel.as_posix(),absolute_path=str(p),folder=folder,class_id=canonical(folder),sha256='',width='',height='',sharpness='',detail_std='',status='candidate_unverified',flags=set(),duplicate_of='',related_paths=set(),error='',dhash=None,thumb=None)
    if normalize(folder) in PENDING_FOLDERS: r['flags'].add('pending_stem_borer_taxonomy')
    elif not r['class_id']: r['flags'].add('unknown_class')
    if p.suffix.lower() not in EXTS:
        r['flags'].add('unsupported'); return r
    try:
        with p.open('rb') as f:
            h=hashlib.sha256()
            for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
        r['sha256']=h.hexdigest()
        with Image.open(p) as im:
            im.load()
            im=ImageOps.exif_transpose(im).convert('RGB')
            r['width'],r['height']=im.size
            if min(im.size)<96: r['flags'].add('small_image')
            gray=im.convert('L')
            g=np.asarray(ImageOps.contain(gray,(256,256),Image.Resampling.LANCZOS),dtype=np.float32)
            if min(g.shape)>=3:
                lap=g[:-2,1:-1]+g[2:,1:-1]+g[1:-1,:-2]+g[1:-1,2:]-4*g[1:-1,1:-1]
                r['sharpness']=round(float(lap.var()),2)
                if r['sharpness']<15: r['flags'].add('possible_blur')
            thumb=np.asarray(im.resize((16,16),Image.Resampling.LANCZOS),dtype=np.uint8)
            detail=float(np.asarray(gray.resize((16,16),Image.Resampling.LANCZOS),dtype=np.float32).std())
            r['detail_std']=round(detail,2)
            if detail<8: r['flags'].add('low_detail')
            else:
                d=np.asarray(gray.resize((9,8),Image.Resampling.LANCZOS),dtype=np.int16)
                r['dhash']=sum(int(v)<<i for i,v in enumerate((d[:,:-1]>d[:,1:]).ravel()))
                r['thumb']=thumb.tobytes()
    except Exception as e:
        r['flags'].add('unreadable'); r['error']=str(e)
    return r

def identify(r): return r['source']+'/'+r['relative_path']
def match(rows):
    groups=defaultdict(list)
    for r in rows:
        if r['sha256'] and not r['flags'] & {'unsupported','unreadable'}: groups[r['sha256']].append(r)
    reps=[]; exact_groups=0; conflicts=0
    for g in groups.values():
        if len(g)>1: exact_groups+=1
        labels={r['class_id'] for r in g}
        if len(labels)>1:
            conflicts+=1
            for r in g: r['flags'].add('exact_label_conflict')
            continue
        # Old copy wins on identical bytes; no claim that either label is correct.
        keep=g[0]; reps.append(keep)
        for r in g[1:]:
            r['flags'].add('exact_same_class_duplicate');r['duplicate_of']=identify(keep)
    # Four 16-bit bands guarantee candidate retrieval for <=3 differing bits.
    # Compare only cross-class pairs and only once, on unique byte hashes.
    buckets=defaultdict(list); near=0
    for r in reps:
        if r['dhash'] is None or not r['class_id']: continue
        h=r['dhash']; bands=[(h>>(16*i))&65535 for i in range(4)]
        for b,key in enumerate(bands):
            for q in buckets[(b,key)]:
                if q['class_id']==r['class_id']: continue
                z=q['dhash']^h
                if any(((z>>(16*i))&65535)==0 for i in range(b)): continue
                if z.bit_count()>3: continue
                a=np.frombuffer(r['thumb'],dtype=np.uint8).astype(np.int16)
                c=np.frombuffer(q['thumb'],dtype=np.uint8).astype(np.int16)
                if float(np.abs(a-c).mean())>8: continue
                near+=1
                for u,v in ((r,q),(q,r)):
                    u['flags'].add('cross_class_near_match');u['related_paths'].add(identify(v))
            buckets[(b,key)].append(r)
    # All copies inherit ambiguity from the retained representative.
    for g in groups.values():
        if 'cross_class_near_match' in g[0]['flags']:
            for r in g[1:]: r['flags'].add('cross_class_near_match');r['related_paths'].update(g[0]['related_paths'])
    for r in rows:
        f=r['flags']
        if f & {'unsupported','unreadable'}: r['status']='excluded'
        elif f & {'exact_label_conflict','cross_class_near_match','unknown_class','pending_stem_borer_taxonomy'}: r['status']='quarantine'
        elif 'exact_same_class_duplicate' in f: r['status']='excluded'
        elif f: r['status']='quarantine'
    return {'exact_duplicate_groups':exact_groups,'exact_label_conflict_groups':conflicts,'cross_class_near_pairs_unique_files':near}

def write_csv(p,rows):
    fields=['source','relative_path','absolute_path','folder','class_id','status','flags','duplicate_of','related_paths','sha256','width','height','sharpness','detail_std','error']
    with p.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader()
        for row in rows:
            r=dict(row);r['flags']=';'.join(sorted(r['flags']));r['related_paths']=';'.join(sorted(r['related_paths']));w.writerow(r)

def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('--old',type=Path,default=Path('data/rice_disease_15class'))
    a.add_argument('--new',type=Path,required=True)
    a.add_argument('--out',type=Path,default=Path('reports/disease_clean_v2/expanded_audit_v1'))
    a.add_argument('--workers',type=int,default=4)
    args=a.parse_args(); old,new,out=(x.expanduser().resolve() for x in (args.old,args.new,args.out))
    if not old.is_dir() or not new.is_dir(): a.error('Both dataset roots must exist.')
    if old==new or old in new.parents or new in old.parents: a.error('Old and new roots must be separate, non-nested folders.')
    if any(out==r or r in out.parents or out in r.parents for r in (old,new)): a.error('Output must be separate from source roots.')
    if out.exists(): a.error('Output exists; choose another --out folder to preserve earlier reports.')
    tasks=[]
    for source,root in [('old',old),('new',new)]:
        files=[p for p in sorted(root.rglob('*')) if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root)]
        if not files: a.error(f'No files found in {root}')
        print(f'{source}: {len(files):,} files',flush=True)
        tasks.extend((source,root,p) for p in files)
    rows=[]
    with ThreadPoolExecutor(max_workers=max(1,args.workers)) as pool:
        for i,r in enumerate(pool.map(probe,tasks),1):
            rows.append(r)
            if i%1000==0: print(f'Scanned {i:,}/{len(tasks):,}',flush=True)
    print('Checking duplicates across both sources...',flush=True)
    counts=match(rows)
    summary={'old_root':str(old),'new_root':str(new),'total_files':len(rows),**counts,'status':dict(Counter(r['status'] for r in rows)),'flags':dict(Counter(f for r in rows for f in r['flags'])),'by_source':{s:dict(Counter(r['status'] for r in rows if r['source']==s)) for s in ('old','new')},'by_class':{c:dict(Counter(r['status'] for r in rows if r['class_id']==c)) for c in CLASSES+['']},'limitations':['Candidate labels are unverified; no disease recognition or unrelated-image AI screening is performed.','Near-match screening is conservative (dHash <=3 and RGB thumbnail MAE <=8); crops and other variants may be missed; unmapped/pending classes are excluded from near-match screening.','Quality thresholds are review heuristics, not diagnosis or automatic deletion.','No source images changed.']}
    summary['proposed_class_count'] = len(CLASSES)
    summary['proposed_classes'] = CLASSES
    summary['pending_folders'] = sorted(PENDING_FOLDERS)
    summary['folder_mapping'] = []
    for (source, folder), group in __import__('itertools').groupby(sorted(rows, key=lambda r:(r['source'],r['folder'])), key=lambda r:(r['source'],r['folder'])):
        group = list(group)
        summary['folder_mapping'].append({'source':source,'folder':folder,'class_id':canonical(folder),'status_counts':dict(Counter(r['status'] for r in group))})
    summary['limitations'].append('Leaf folders mapped provisionally to leaf_roller; insect versus damage images require verification. Generic stem borer is quarantined, not assigned to a species. Neck and leaf blast are distinct symptom labels, not different pathogens.')
    out.mkdir(parents=True,exist_ok=False)
    write_csv(out/'all_images.csv',rows)
    for name in ('candidate_unverified','quarantine','excluded'): write_csv(out/(name+'.csv'),[r for r in rows if r['status']==name])
    (out/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2));print(f'Reports: {out}\nNo source images modified.')
if __name__=='__main__': main()
