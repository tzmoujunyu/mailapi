const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const source=fs.readFileSync(path.resolve(__dirname,'../../mailapi_shared/static/item-interactions.js'),'utf8');
function fixture(t){
  const dom=new JSDOM(`<article data-item-action="[data-primary]"><h3><button data-primary>编辑模型</button></h3><p>模型地址</p><button data-secondary><svg><path/></svg>停用</button><a href="#download">下载</a><label><input type="checkbox">选择</label><details><summary>更多</summary><span>菜单内容</span></details><span contenteditable="true">文字</span><span data-item-ignore>独立区域</span></article>`,{runScripts:'outside-only'});
  t.after(()=>dom.window.close());const w=dom.window,item=w.document.querySelector('article'),action=item.querySelector('[data-primary]');let opens=0,secondary=0;
  action.addEventListener('click',()=>opens++);item.querySelector('[data-secondary]').addEventListener('click',()=>secondary++);
  w.eval(source);return {w,item,action,get opens(){return opens;},get secondary(){return secondary;}};
}
test('item background and nested text invoke the native primary action once and preserve focus',t=>{
  const f=fixture(t);f.item.querySelector('p').click();assert.equal(f.opens,1);assert.equal(f.w.document.activeElement,f.action);
  f.item.click();assert.equal(f.opens,2);f.action.click();assert.equal(f.opens,3);
  assert.equal(f.action.tabIndex,0);assert.equal(f.item.hasAttribute('tabindex'),false);
});
test('secondary buttons, links, form controls, menus and editable text never open the item',t=>{
  const f=fixture(t);for(const selector of ['[data-secondary] path','a','input','label','summary','details span','[contenteditable]','[data-item-ignore]']){
    f.item.querySelector(selector).dispatchEvent(new f.w.MouseEvent('click',{bubbles:true,cancelable:true,button:0}));
  }
  assert.equal(f.opens,0);assert.equal(f.secondary,1);
});
test('dragging to select text and modified clicks do not activate items',t=>{
  const f=fixture(t),selection=f.w.getSelection(),range=f.w.document.createRange();range.selectNodeContents(f.item.querySelector('p'));selection.addRange(range);
  f.item.querySelector('p').click();assert.equal(f.opens,0);selection.removeAllRanges();
  for(const options of [{ctrlKey:true},{metaKey:true},{altKey:true},{shiftKey:true},{button:1}])f.item.dispatchEvent(new f.w.MouseEvent('click',{bubbles:true,button:0,...options}));
  assert.equal(f.opens,0);f.item.click();assert.equal(f.opens,1);
});
test('disabled, hidden, inert and canceled actions remain inactive; newly rendered items work',t=>{
  const f=fixture(t);f.action.disabled=true;f.item.click();assert.equal(f.opens,0);f.action.disabled=false;
  for(const attribute of ['hidden','inert']){f.action.setAttribute(attribute,'');f.item.click();assert.equal(f.opens,0);f.action.removeAttribute(attribute);}
  f.item.addEventListener('click',event=>event.preventDefault(),{once:true});f.item.click();assert.equal(f.opens,0);
  const replacement=f.item.cloneNode(true);f.item.replaceWith(replacement);let opened=0;replacement.querySelector('[data-primary]').addEventListener('click',()=>opened++);
  replacement.querySelector('p').click();assert.equal(opened,1);
});
