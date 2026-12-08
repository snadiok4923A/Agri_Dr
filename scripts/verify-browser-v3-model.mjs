import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync,readdirSync} from 'node:fs';
import {dirname,join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
const root=resolve(dirname(fileURLToPath(import.meta.url)),'..');
const version="rice-disease-v3-large-320-experimental", pins={"manifest.json": {"bytes": 658, "sha256": "98b4d7bc41b01cbcb17aa4c2d6f623ba0f1d8c62eee32bd0f75da03e35f84484"}, "model.onnx": {"bytes": 16915981, "sha256": "edf0107f69487907c49d3f7fbd28cb1e18cfe41522e23ebaf79ae35fc6b0f361"}, "model_metadata.json": {"bytes": 4385, "sha256": "4f558eb847b5c9c4040d0c3e2d5f3ed06cf813dc8366bf40d250b3af2c763091"}, "onnx_parity.json": {"bytes": 374, "sha256": "6d7eca40333ad33c61603a87598df32703716072b40962345966758180de68e0"}}, classes=["bacterial_leaf_blight", "bacterial_leaf_streak", "bacterial_panicle_blight", "bacterial_stripe_disease", "brown_spot", "dead_heart", "downy_mildew", "healthy_rice_leaf", "hispa", "leaf_blast", "leaf_smut", "leaf_roller", "tungro", "white_stem_borer", "yellow_stem_borer", "brown_planthopper", "green_leafhopper", "leaf_scald", "narrow_brown_spot", "neck_blast", "rice_bug", "sheath_blight", "whorl_maggot"];
const digest=b=>createHash('sha256').update(b).digest('hex');
const canonical=b=>Buffer.from(b.toString('utf8').replace(/\r\n/g,'\n'),'utf8');
const site=resolve(root,process.argv[2]||'public'), models=join(site,'models'), dir=join(models,version);
assert.deepEqual(readdirSync(models).sort(),[version]);
assert.deepEqual(readdirSync(dir).sort(),Object.keys(pins).sort());
for(const [name,pin] of Object.entries(pins)){
 const raw=readFileSync(join(dir,name)), b=name.endsWith('.json')?canonical(raw):raw;
 assert.equal(b.length,pin.bytes,name+' size'); assert.equal(digest(b),pin.sha256,name+' hash');
}
const metadata=JSON.parse(readFileSync(join(dir,'model_metadata.json'),'utf8'));
assert.equal(metadata.model_version,version);assert.equal(metadata.checkpoint_sha256,"b00dc2212343bf2cbb59132c13e6f58e3176dfd52043c09da50a7ff80cfb519d");
assert.deepEqual(metadata.class_order,classes);assert.equal(metadata.num_classes,23);
assert.deepEqual(metadata.onnx.input_shape,[1,3,320,320]);assert.deepEqual(metadata.onnx.output_shape,[1,23]);
assert.equal(metadata.onnx.sha256,pins['model.onnx'].sha256);assert.equal(metadata.warning_threshold_ui,.8);
assert.equal(metadata.confidence_calibrated,false);assert.equal(metadata.field_accuracy_verified,false);
assert.equal(digest(canonical(readFileSync(join(root,'src/services/v3BrowserStagePreprocess.mjs')))),"64448a1a67eb5b52ee3e1c81673b796f30635cf4216cbe47162372803681409f");
function walk(path){for(const entry of readdirSync(path,{withFileTypes:true})){
 const next=join(path,entry.name);assert.ok(!entry.isSymbolicLink(),'Unexpected symlink: '+next);
 if(entry.isDirectory()){
  assert.ok(!/^(?:KRISIVEDA-ML|rice_disease_15class|datasets?|checkpoints?|reports|\.venv.*)$/i.test(entry.name),'Private training directory: '+next);walk(next);
 }else{
  assert.ok(!/\.(?:pt|pth|ckpt|pkl|pickle|joblib|safetensors|h5|keras|tflite)$/i.test(entry.name),'Training artifact: '+next);
  if(/\.onnx$/i.test(entry.name))assert.equal(next,join(dir,'model.onnx'));
 }
}}
walk(site);console.log('Verified V3 '+site+': 23 classes, frozen ONNX and preprocessing.');
