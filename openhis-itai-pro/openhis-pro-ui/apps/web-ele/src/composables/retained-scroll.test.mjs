import assert from 'node:assert/strict';
import test from 'node:test';
import {capturePageScroll,restorePageScroll} from './retained-scroll.ts';
test('each open page restores its own vertical and horizontal reading positions',()=>{
 const child={scrollTop:1377,scrollLeft:120,isConnected:true};
 const root={scrollTop:80,scrollLeft:0,isConnected:true,querySelectorAll:()=>[child,{scrollTop:0,scrollLeft:0}]};
 const captured=capturePageScroll(root);assert.equal(captured.length,2);
 root.scrollTop=0;child.scrollTop=0;child.scrollLeft=0;restorePageScroll(captured);
 assert.equal(root.scrollTop,80);assert.equal(child.scrollTop,1377);assert.equal(child.scrollLeft,120);
 child.isConnected=false;child.scrollTop=0;restorePageScroll(captured);assert.equal(child.scrollTop,0);
});
