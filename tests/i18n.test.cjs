const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');

// A small DOM fixture exercises the actual localization runtime without browser dependencies.
class TextNode {
  constructor(value) { this.nodeType = 3; this.nodeValue = value; this.childNodes = []; }
  get textContent() { return this.nodeValue; }
}
class Element {
  constructor(tag = 'div', attrs = {}, children = []) {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.attrs = { ...attrs };
    this.dataset = { language: attrs['data-language'] }; this.childNodes = children;
    children.forEach(child => { child.parentElement = this; });
    this.value = ''; this.checked = false;
  }
  matches(selectors) {
    return selectors.split(',').some(s => s[0] === '#' ? this.attrs.id === s.slice(1)
      : s[0] === '[' ? Object.hasOwn(this.attrs, s.slice(1,-1)) : this.tagName.toLowerCase() === s);
  }
  closest(selectors) { return this.matches(selectors) ? this : this.parentElement?.closest(selectors); }
  hasAttribute(key) { return Object.hasOwn(this.attrs, key); }
  getAttribute(key) { return this.attrs[key] ?? null; }
  setAttribute(key,value) { this.attrs[key] = value; }
  get textContent() { return this.childNodes.map(c => c.textContent).join(''); }
}
async function fixture(saved, storageBlocked = false) {
  const listeners = {}; const storage = new Map(saved ? [['tela.ui.language', saved]] : []);
  const label = new Element('button', { title: '保存设置' }, [new TextNode('设置')]);
  const prompt = new Element('textarea', { placeholder: '描述画面与声音' }, [new TextNode('视频生成：一只猫')]);
  prompt.value = '视频生成：一只猫';
  const select = new Element('select', {}, [new Element('option', {value:'auto'}, [new TextNode('自动')])]);
  select.value = 'auto';
  const skip = new Element('span', {'data-i18n-skip':''}, [new TextNode('视频生成.png')]);
  const cli = new Element('pre', {id:'pCliOut'}, [new TextNode('--prompt 视频生成')]);
  const close = new Element('button', {'data-i18n-key':'action.close'}, [new TextNode('关闭')]);
  const langButtons = ['zh-CN','zh-TW','en'].map(locale => new Element('button', {'data-language':locale}));
  const body = new Element('body', {}, [label,prompt,select,skip,cli,close,...langButtons]);
  let callback;
  const context = vm.createContext({
    console, window: {}, document: {body,documentElement:{},querySelectorAll:()=>langButtons,
      addEventListener:(name,fn)=>{listeners[name]=fn;}},
    localStorage: {getItem:key=>{if(storageBlocked) throw Error('blocked'); return storage.get(key);},
      setItem:(key,value)=>{if(storageBlocked) throw Error('blocked'); storage.set(key,value);}},
    MutationObserver: class {constructor(fn){callback=fn;} observe(){} disconnect(){}},
    fetch: async url=>({ok:true,json:async()=>JSON.parse(read('studio'+url.replace('/static','/static')))})
  });
  vm.runInContext(read('studio/static/i18n.js'),context);
  await context.window.I18n.ready; await listeners.DOMContentLoaded();
  return {i18n:context.window.I18n,context,storage,label,prompt,select,skip,cli,close,body,
    mutate:changes=>callback(changes)};
}

test('Chinese default, immediate switching, exact restoration, values and identifiers untouched',async()=>{
  const f=await fixture();
  assert.equal(f.i18n.language,'zh-CN'); assert.equal(f.label.textContent,'设置');
  for(let i=0;i<3;i++) {
    f.i18n.setLanguage('en'); assert.equal(f.label.textContent,'Settings');
    assert.equal(f.label.getAttribute('title'),'Save settings');
    assert.equal(f.prompt.getAttribute('placeholder'),'Video Prompt');
    assert.equal(f.close.textContent,'Close');
    assert.equal(f.prompt.value,'视频生成：一只猫'); assert.equal(f.prompt.textContent,'视频生成：一只猫');
    assert.equal(f.select.value,'auto'); assert.equal(f.select.childNodes[0].getAttribute('value'),'auto');
    assert.equal(f.skip.textContent,'视频生成.png'); assert.equal(f.cli.textContent,'--prompt 视频生成');
    f.i18n.setLanguage('zh-CN'); assert.equal(f.label.textContent,'设置');
    assert.equal(f.label.getAttribute('title'),'保存设置'); assert.equal(f.close.textContent,'关闭');
  }
});
test('saved locale survives a new session; invalid or blocked storage has a Chinese fallback',async()=>{
  const f=await fixture(); f.i18n.setLanguage('en');
  assert.equal((await fixture(f.storage.get('tela.ui.language'))).label.textContent,'Settings');
  assert.equal((await fixture('invalid')).i18n.language,'zh-CN');
  const blocked=await fixture('en',true); blocked.i18n.setLanguage('en');
  assert.equal(blocked.label.textContent,'Settings');
});
test('dynamic API messages, attributes and button restoration retain their Chinese source',async()=>{
  const f=await fixture('en');
  f.label.childNodes[0].nodeValue='任务已完成';
  f.mutate([{type:'characterData',target:f.label.childNodes[0]}]);
  assert.equal(f.label.textContent,'Task complete');
  assert.equal(f.i18n.sourceText(f.label),'任务已完成');
  f.label.setAttribute('title','模型管家');
  f.mutate([{type:'attributes',target:f.label}]);
  assert.equal(f.label.getAttribute('title'),'Models');
  const added=new Element('span',{},[new TextNode('请先配置模型目录')]);
  added.parentElement=f.body; f.body.childNodes.push(added);
  f.mutate([{type:'childList',addedNodes:[added]}]);
  assert.equal(added.textContent,'Set a model folder first.');
  f.i18n.setLanguage('zh-CN'); assert.equal(added.textContent,'请先配置模型目录');
  assert.equal(f.label.getAttribute('title'),'模型管家');
});
test('prompts in logs and status, custom names, filenames, paths and model IDs remain verbatim',async()=>{
  const {i18n}=await fixture('en');
  const raw='[12:00:00] [PROMPT UTF-8] 视频生成：一只猫\n设置：English prompt';
  assert.equal(i18n.text(i18n.taskText(raw)),raw);
  assert.equal(i18n.text('已应用流派：'+i18n.protect('视频生成')),'Pipeline applied: 视频生成');
  const name='视频生成.png'; assert.equal(i18n.text(name),name);
  const filePath=String.raw`C:\模型\视频生成.png`;
  assert.equal(i18n.text('找不到角色参考图：'+filePath),'Character reference image not found: '+filePath);
  assert.equal(i18n.text('minimax_h3_ref2va_pruned_int8_convrot.safetensors'),'minimax_h3_ref2va_pruned_int8_convrot.safetensors');
  i18n.setLanguage('zh-CN'); assert.equal(i18n.text(i18n.taskText(raw)),raw);
});
test('missing keys are reported, with visible source fallback',async()=>{
  const {i18n}=await fixture('en'); assert.equal(i18n.text('未登记的翻译'),'未登记的翻译');
  assert.ok(i18n.missing.has('未登记的翻译'));
});
test('English covers Chinese keys and complete source phrases',()=>{
  const en=JSON.parse(read('studio/static/locales/en.json'));
  const zh=JSON.parse(read('studio/static/locales/zh-CN.json'));
  for (const key of Object.keys(zh)) assert.ok(Object.hasOwn(en, key), key);
  // English can override complete phrases without adding duplicate entries to the source dictionary.
  for (const key of Object.keys(en).filter(key => !Object.hasOwn(zh, key))) {
    assert.match(key, /[\u3400-\u9fff]/, key);
  }
  for(const [key,value] of Object.entries(en)) {assert.ok(value.trim(),key);assert.ok(!/[\u3400-\u9fff]/.test(value),key);}
  const html=read('studio/static/index.html').replace(/<div class="language-switch"[\s\S]*?<\/div>/,'');
  for(const phrase of html.match(/[\u3400-\u9fff]+/g)||[]) assert.ok(Object.hasOwn(en,phrase),phrase);
});
test('generation payloads stay identical across languages for all tasks and modes',async()=>{
  const f=await fixture(); const forms=new Map();
  f.context.document.getElementById=id=>{
    if(!forms.has(id)) forms.set(id,{value:'auto',checked:true});return forms.get(id);
  };
  f.context.window.addEventListener=()=>{};
  const script=read('studio/static/index.html').match(/<script>([\s\S]*?)<\/script>/)[1];
  f.context.I18n=f.i18n; vm.runInContext(script,f.context);
  vm.runInContext("state.video.prompt='视频生成：猫';state.image.prompt='生图：猫';state.swap.customPrompt='换人：猫';state.swap.roleDesc='角色：猫'",f.context);
  for(const mode of ['beginner','pro']) for(const task of ['image','video','swap']) {
    vm.runInContext(`mode='${mode}';task='${task}'`,f.context);
    f.i18n.setLanguage('zh-CN'); const before=vm.runInContext('JSON.stringify(buildTaskPayload(true))',f.context);
    f.i18n.setLanguage('en'); const after=vm.runInContext('JSON.stringify(buildTaskPayload(true))',f.context);
    assert.equal(after,before,mode+'/'+task);
  }
});

test('Traditional Chinese labels and data survive language changes',async()=>{
  const f=await fixture('zh-TW');
  assert.equal(f.label.textContent,'設定');
  assert.equal(f.label.getAttribute('title'),'儲存設定');
  assert.equal(f.i18n.text('❌ 接口返回错误 (400)：'),'❌ API 回傳錯誤 (400)：');
  assert.equal(f.i18n.text(f.i18n.protect('视频生成：猫')),'视频生成：猫');
  assert.equal(f.i18n.text('猫.png'),'猫.png');
  f.i18n.setLanguage('en'); f.i18n.setLanguage('zh-TW');
  assert.equal(f.prompt.value,'视频生成：一只猫');
  assert.equal(f.close.textContent,'關閉');
  const load=locale=>JSON.parse(read('studio/static/locales/'+locale+'.json'));
  assert.deepEqual(Object.keys(load('zh-TW')).sort(),Object.keys(load('zh-CN')).sort());
});

test('Beginner swap blur_mode syncs and drag-drop prevents navigation while uploading',async()=>{
  const f=await fixture(); const forms=new Map(); const listeners={}; const uploaded=[];
  f.context.document.getElementById=id=>{
    if(!forms.has(id)) forms.set(id,{value:id==='psBlur'||id==='bSwapBlur'?'none':'auto',checked:true,classList:{toggle(){},add(){},remove(){}},querySelector:()=>null,appendChild(){},textContent:''});
    return forms.get(id);
  };
  f.context.document.addEventListener=(type,fn)=>{(listeners[type]=listeners[type]||[]).push(fn);};
  f.context.document.querySelectorAll=()=>[];
  f.context.window.addEventListener=()=>{};
  f.context.setTimeout=()=>{}; f.context.clearTimeout=()=>{};
  f.context.FormData=class{constructor(){this.entries=[];} append(k,v){this.entries.push([k,v]);}};
  f.context.fetch=async(url,opts)=>{
    if(url==='/api/upload'){uploaded.push(opts);return{ok:true,json:async()=>({path:'/up/r.png',url:'/outputs/uploads/r.png',orig_name:'r.png',media_type:'image',meta:{}})};}
    return{ok:true,json:async()=>({})};
  };
  const script=read('studio/static/index.html').match(/<script>([\s\S]*?)<\/script>/)[1];
  f.context.I18n=f.i18n; vm.runInContext(script,f.context);

  // 1. Beginner blur_mode sync & payload parity
  vm.runInContext("mode='beginner';task='swap';syncSwapField('blur','head_only')",f.context);
  assert.equal(forms.get('bSwapBlur').value,'head_only');
  assert.equal(forms.get('psBlur').value,'head_only');
  assert.equal(vm.runInContext("buildTaskPayload(true).blur_mode",f.context),'head_only');

  // 2. Global drag-drop handler binds & blocks browser default navigation
  vm.runInContext("bindDropZones()",f.context);
  assert.ok(listeners.dragover?.length && listeners.drop?.length);
  const dropEl={classes:new Set(),classList:{add:c=>dropEl.classes.add(c),remove:c=>dropEl.classes.delete(c)},contains:()=>false,getAttribute:a=>a==='onclick'?"pickFile('swapRole')":null};
  const targetNode={closest:sel=>sel.includes('.drop')?dropEl:null};
  let prevented=0,stopped=0;
  const dt={types:['Files'],dropEffect:'',files:[{name:'role.png',type:'image/png'}]};
  listeners.dragover[0]({target:targetNode,dataTransfer:dt,preventDefault:()=>{prevented++;}});
  assert.equal(prevented,1); assert.equal(dt.dropEffect,'copy'); assert.ok(dropEl.classes.has('dragover'));
  await listeners.drop[0]({target:targetNode,dataTransfer:dt,preventDefault:()=>{prevented++;},stopPropagation:()=>{stopped++;}});
  assert.equal(prevented,2); assert.equal(stopped,1); assert.ok(!dropEl.classes.has('dragover'));
  await new Promise(r=>setTimeout(r,20));
  assert.equal(uploaded.length,1);
  assert.equal(vm.runInContext("state.swap.rolePath",f.context),'/up/r.png');

  // 3. Dropping outside a drop zone still prevents browser file:// navigation
  let outerPrevented=0;
  listeners.drop[0]({target:{closest:()=>null},dataTransfer:{types:['Files'],files:[{name:'x.png',type:'image/png'}]},preventDefault:()=>{outerPrevented++;},stopPropagation:()=>{}});
  assert.equal(outerPrevented,1);
});
