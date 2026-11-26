export interface ScrollPosition {element:HTMLElement;top:number;left:number}
export function capturePageScroll(root:HTMLElement):ScrollPosition[] {
  return [root,...root.querySelectorAll<HTMLElement>('*')]
    .filter(element=>element.scrollTop!==0 || element.scrollLeft!==0)
    .map(element=>({element,top:element.scrollTop,left:element.scrollLeft}));
}
export function restorePageScroll(positions:ScrollPosition[]) {
  for(const {element,top,left} of positions){
    if(element.isConnected){element.scrollTop=top;element.scrollLeft=left;}
  }
}
