import { getCurrentInstance, nextTick, onActivated, onBeforeUnmount } from 'vue';
import { onBeforeRouteLeave } from 'vue-router';
import { capturePageScroll, restorePageScroll, type ScrollPosition } from './retained-scroll';

/** In-memory positions belong to this open tab, not localStorage or another user. */
export function useRetainedPageScroll() {
  const instance=getCurrentInstance();
  let positions:ScrollPosition[]=[];
  onBeforeRouteLeave(()=>{
    const root=instance?.proxy?.$el;
    if(!(root instanceof HTMLElement))return;
    positions=capturePageScroll(root);
  });
  onActivated(async()=>{
    await nextTick();
    restorePageScroll(positions);
  });
  onBeforeUnmount(()=>{positions=[];});
}
