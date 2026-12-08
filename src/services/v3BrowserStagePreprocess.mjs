
const SIZE = 320, BG = [124,116,104], PREC = 2 ** 22, f = Math.fround;
const mean = Float32Array.from([.485,.456,.406]);
const std = Float32Array.from([.229,.224,.225]);
const roundEven = x => {const n=Math.floor(x), d=x-n; return d<.5 || (d===.5 && n%2===0) ? n : n+1;};
const byte = x => Math.max(0,Math.min(255,Math.floor(x/PREC)));
export function dimensions(w,h) {
  if (!Number.isSafeInteger(w)||!Number.isSafeInteger(h)||w<1||h<1||w*h>25000000) throw Error('Invalid image dimensions');
  const nw=w>=h?SIZE:roundEven(w/h*SIZE), nh=h>=w?SIZE:roundEven(h/w*SIZE);
  if(nw<1||nh<1) throw Error('Image aspect ratio too extreme');
  return [nw,nh];
}
function coefficients(n,m) {
  const scale=n/m, support=Math.max(1,scale);
  return Array.from({length:m},(_,i)=>{
    const center=(i+.5)*scale, start=Math.max(0,Math.trunc(center-support+.5)), end=Math.min(n,Math.trunc(center+support+.5));
    const weights=Array.from({length:end-start},(_,k)=>Math.max(0,1-Math.abs((k+start-center+.5)/support)));
    const total=weights.reduce((a,b)=>a+b,0);
    return {start, weights:weights.map(x=>Math.floor(x/total*PREC+.5))};
  });
}
export function rgbaToV3Tensor({data,width:w,height:h}) {
  const [nw,nh]=dimensions(w,h);
  if (!(data instanceof Uint8Array || data instanceof Uint8ClampedArray)||data.length!==w*h*4) throw Error('Invalid RGBA data');
  const hx=coefficients(w,nw), vy=coefficients(h,nh);
  // Resize in horizontal then vertical order; Pillow rounds each 8-bit pass.
  const mid=new Uint8Array(h*nw*3);
  for(let y=0;y<h;y++) for(let x=0;x<nw;x++) {
    const {start,weights}=hx[x];
    for(let c=0;c<3;c++) {
      let s=PREC/2;
      for(let k=0;k<weights.length;k++) {
        const i=(y*w+start+k)*4, a=data[i+3];
        s+=Math.floor((data[i+c]*a+BG[c]*(255-a)+127)/255)*weights[k];
      }
      mid[(y*nw+x)*3+c]=byte(s);
    }
  }
  const result=new Float32Array(3*SIZE*SIZE), ox=Math.floor((SIZE-nw)/2), oy=Math.floor((SIZE-nh)/2);
  const normalize=(v,c)=>f(f(f(v/255)-mean[c])/std[c]);
  for(let c=0;c<3;c++) result.fill(normalize(BG[c],c),c*SIZE*SIZE,(c+1)*SIZE*SIZE);
  for(let y=0;y<nh;y++) for(let x=0;x<nw;x++) {
    const {start,weights}=vy[y];
    for(let c=0;c<3;c++) {
      let s=PREC/2;
      for(let k=0;k<weights.length;k++) s+=mid[((start+k)*nw+x)*3+c]*weights[k];
      result[c*SIZE*SIZE+(y+oy)*SIZE+x+ox]=normalize(byte(s),c);
    }
  }
  return result;
}
export async function preprocessV3Image(file) {
  if (!file || file.size>10*1024*1024 || !file.size || !['image/jpeg','image/png','image/webp'].includes(file.type)) throw Error('Choose JPG, PNG or WEBP under 10 MB');
  const bitmap=await createImageBitmap(file,{imageOrientation:'from-image',premultiplyAlpha:'none',colorSpaceConversion:'none'});
  let canvas;
  try {
    dimensions(bitmap.width,bitmap.height);
    canvas=document.createElement('canvas');canvas.width=bitmap.width;canvas.height=bitmap.height;
    const ctx=canvas.getContext('2d',{willReadFrequently:true,colorSpace:'srgb'});
    if(!ctx) throw Error('Canvas unavailable');
    ctx.drawImage(bitmap,0,0);
    return rgbaToV3Tensor(ctx.getImageData(0,0,canvas.width,canvas.height));
  } finally {bitmap.close();if(canvas){canvas.width=0;canvas.height=0;}}
}
