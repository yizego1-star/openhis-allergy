export type HeaderCell = { key: string; title: string; colspan: number; rowspan: number };
type HeaderNode = { key: string; title: string; children: HeaderNode[]; field?: string };
// Only use recorded header paths / literal hierarchical keys. Never derive a
// clinical column from row position, a guessed label, or a drug mention.
export function compoundHeaderRows(fields: string[], paths: Record<string, string[]> = {}): HeaderCell[][] {
  const roots: HeaderNode[] = [];
  let depth = 1;
  fields.forEach((field, index) => {
    const parts = paths[field]?.length ? paths[field]! : /[›>→]/.test(field) ? field.split(/[›>→]/).map(x=>x.trim()).filter(Boolean)
      : /^[\u4e00-\u9fff].*_/.test(field) && !/_\d+$/.test(field) ? field.split('_').filter(Boolean) : [field];
    depth = Math.max(depth, parts.length);
    let siblings = roots;
    parts.forEach((title, level) => {
      const leaf = level === parts.length - 1;
      const previous = siblings.at(-1);
      const node = !leaf && previous && !previous.field && previous.title === title ? previous
        : {key:leaf?field:`header-group:${index}:${level}`, title, children:[], ...(leaf?{field}: {})};
      if (node !== previous) siblings.push(node);
      siblings = node.children;
    });
  });
  const result: HeaderCell[][] = Array.from({length:depth},()=>[]);
  const leaves = (node:HeaderNode):number => node.field?1:node.children.reduce((sum,child)=>sum+leaves(child),0);
  const visit = (nodes:HeaderNode[],level:number) => nodes.forEach(node=>{
    result[level]!.push({key:node.key,title:node.title,colspan:leaves(node),rowspan:node.field?depth-level:1});
    if(node.children.length) visit(node.children,level+1);
  });
  visit(roots,0);
  return result;
}

export function clampSplit(value:number) {return Number.isFinite(value)?Math.min(80,Math.max(20,value)):45;}
export function splitAt(pointerX:number,left:number,width:number) {return clampSplit(width>0?(pointerX-left)/width*100:45);}
