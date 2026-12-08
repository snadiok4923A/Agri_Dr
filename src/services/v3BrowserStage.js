import {preprocessV3Image} from './v3BrowserStagePreprocess.mjs';
import * as ort from 'onnxruntime-web/wasm';
import wasmUrl from 'onnxruntime-web/ort-wasm-simd-threaded.wasm?url';
import mjsUrl from 'onnxruntime-web/ort-wasm-simd-threaded.mjs?url';
const VERSION='rice-disease-v3-large-320-experimental';
const SHA='edf0107f69487907c49d3f7fbd28cb1e18cfe41522e23ebaf79ae35fc6b0f361';
const CHECKPOINT='b00dc2212343bf2cbb59132c13e6f58e3176dfd52043c09da50a7ff80cfb519d';
const CLASSES=["bacterial_leaf_blight", "bacterial_leaf_streak", "bacterial_panicle_blight", "bacterial_stripe_disease", "brown_spot", "dead_heart", "downy_mildew", "healthy_rice_leaf", "hispa", "leaf_blast", "leaf_smut", "leaf_roller", "tungro", "white_stem_borer", "yellow_stem_borer", "brown_planthopper", "green_leafhopper", "leaf_scald", "narrow_brown_spot", "neck_blast", "rice_bug", "sheath_blight", "whorl_maggot"];
const BASE=`${import.meta.env.BASE_URL}models/rice-disease-v3-large-320-experimental/`;
const digest=async bytes=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');
let sessionPromise, queue=Promise.resolve();
async function get(name){const res=await fetch(BASE+name,{cache:'no-store'});if(!res.ok)throw Error(`${name}: ${res.status}`);return res.arrayBuffer();}
function load(){
 if(!sessionPromise)sessionPromise=(async()=>{
  const manifest=JSON.parse(new TextDecoder().decode(await get('manifest.json')));
  if(manifest.model_version!==VERSION||manifest.checkpoint_sha256!==CHECKPOINT||manifest.num_classes!==23||manifest.files?.['model.onnx']?.sha256!==SHA)throw Error('V3 manifest mismatch');
  const [weights,metadata]=await Promise.all([get('model.onnx'),get('model_metadata.json')]);
  if(weights.byteLength!==16915981||await digest(weights)!==SHA||await digest(new TextEncoder().encode(new TextDecoder().decode(metadata).replace(/\r\n/g,'\n')))!==manifest.files['model_metadata.json'].sha256)throw Error('V3 integrity failure');
  const meta=JSON.parse(new TextDecoder().decode(metadata));
  if(meta.model_version!==VERSION||meta.checkpoint_sha256!==CHECKPOINT||meta.image_size!==320||JSON.stringify(meta.class_order)!==JSON.stringify(CLASSES)||meta.classes?.length!==23||meta.classes.some((c,i)=>c.class_id!==CLASSES[i]))throw Error('V3 metadata mismatch');
  ort.env.wasm.numThreads=1;ort.env.wasm.proxy=false;ort.env.wasm.wasmPaths={wasm:wasmUrl,mjs:mjsUrl};
  const session=await ort.InferenceSession.create(new Uint8Array(weights),{executionProviders:['wasm']});
  if(session.inputNames.join()!=='images'||session.outputNames.join()!=='logits'){await session.release();throw Error('V3 session mismatch');}
  console.info('[KRISIVEDA V3 browser stage] verified ONNX',SHA);
  return {session,meta};
 })().catch(e=>{sessionPromise=undefined;throw e;});
 return sessionPromise;
}
export async function analyzeV3BrowserStage(file){
 const tensor=await preprocessV3Image(file);
 const {session,meta}=await load();
 const task=queue.then(async()=>{
  const result=await session.run({images:new ort.Tensor('float32',tensor,[1,3,320,320])});
  const logits=result.logits;
  if(logits.type!=='float32'||logits.dims.join()!=='1,23'||logits.data.length!==23||!logits.data.every(Number.isFinite))throw Error('Invalid V3 logits');
  const max=Math.max(...logits.data), exp=Array.from(logits.data,x=>Math.exp(x-max)), total=exp.reduce((a,b)=>a+b,0);
  const p=exp.map(x=>x/total), indices=p.map((_,i)=>i).sort((a,b)=>p[b]-p[a]||a-b).slice(0,3);
  const top_predictions=indices.map(i=>({...meta.classes[i],disease:meta.classes[i].display_name,confidence:p[i]}));
  const best=top_predictions[0];
  console.info('[KRISIVEDA V3 browser stage] predictions',top_predictions);
  return {status:'uncertain',class_id:null,disease:null,display_name:null,category:null,confidence:best.confidence,top_predictions,model_version:VERSION,classes_total:23,threshold:.8,disclaimer:'Possible matches, not a confirmed diagnosis.',message:'Possible matches only.'};
 });
 queue=task.catch(()=>{});return task;
}
