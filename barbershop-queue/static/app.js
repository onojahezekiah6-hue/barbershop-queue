const $=s=>document.querySelector(s);
async function api(path,opts={}){
  const h={'Content-Type':'application/json'};
  const tok=sessionStorage.getItem('barberToken'); if(tok)h['X-Barber-Token']=tok;
  const r=await fetch('/api/'+path,{method:opts.body?'POST':(opts.method||'GET'),headers:h,body:opts.body?JSON.stringify(opts.body):undefined});
  const j=await r.json(); if(!r.ok)throw Object.assign(new Error(j.error||'Request failed'),{status:r.status}); return j;
}
const naira=n=>'₦'+Number(n).toLocaleString();
const pad=n=>String(n).padStart(3,'0');
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function beep(){try{const a=new AudioContext(),o=a.createOscillator();o.connect(a.destination);o.frequency.value=880;o.start();setTimeout(()=>{o.stop();a.close()},300)}catch(e){}}
