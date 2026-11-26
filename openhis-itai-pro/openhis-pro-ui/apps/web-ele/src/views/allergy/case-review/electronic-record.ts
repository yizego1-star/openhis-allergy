export type DataPath = Array<string | number>;
export type ElectronicGroup = { path: DataPath; rows: any[]; fields: string[]; longForm: boolean; fragments: boolean };
const ignored = new Set(['table_columns', 'table_headers', 'columns', 'table_header_paths', '电子表头', '表头显示名', '原识别表格存档']);
export function electronicGroups(data: any, path: DataPath = [], result: ElectronicGroup[] = [], declaredColumns: string[] = []) {
  if (Array.isArray(data) && data.length) {
    const objects = data.every(row => row && typeof row === 'object' && !Array.isArray(row));
    if (objects) result.push({path, rows:data, fields:[...new Set<string>([...declaredColumns,...data.flatMap(row => Object.keys(row))])],
      longForm:data.every(row => '字段' in row && '值' in row), fragments:false});
    else if (data.every(value => value === null || typeof value !== 'object')) result.push({path, rows:data, fields:['识别值'], longForm:false, fragments:true});
  } else if (data && typeof data === 'object') {
    const headers=data.table_columns||data.columns||[];
    const declared=Array.isArray(headers)?headers.filter((column:any)=>typeof column==='string'):[];
    for (const [key, value] of Object.entries(data)) if (!ignored.has(key)) electronicGroups(value, [...path,key],result,['rows','table_rows'].includes(key)?declared:[]);
  }
  return result;
}
export function isCheckboxValue(value: any) {
  return typeof value === 'boolean' || /^(勾选|未勾选)$/.test(String(value)) || /[☐□☑☒✓✔]/.test(String(value));
}
export function inlineChoices(value: any) {
  const text=String(value ?? '');
  const matches=[...text.matchAll(/[☐□☑☒✓✔]/g)];
  return matches.map((match,index)=>({position:match.index!,checked:/[☑☒✓✔]/.test(match[0]),
    label:text.slice(match.index!+1,matches[index+1]?.index ?? text.length)}));
}
export function toggleInlineChoice(value: string,index: number,checked: boolean) {
  const choice=inlineChoices(value)[index];
  if(!choice) throw new Error('Invalid checkbox');
  return value.slice(0,choice.position)+(checked?'☑':'☐')+value.slice(choice.position+1);
}
export function editInlineChoiceLabel(value:string,index:number,label:string) {
  const choices=inlineChoices(value);
  const choice=choices[index];
  if(!choice) throw new Error('Invalid checkbox');
  // Preserve its existing mark and every other option / prefix.
  return value.slice(0,choice.position+1)+label+value.slice(choices[index+1]?.position ?? value.length);
}
export function checkboxValue(value: any, checked: boolean) {
  if (typeof value === 'boolean') return checked;
  if (/^(勾选|未勾选)$/.test(String(value))) return checked ? '勾选' : '未勾选';
  return `${checked ? '☑' : '☐'}${String(value).slice(1)}`;
}
export function isChecked(value: any) { return value === true || value === '勾选' || /^[☑☒✓✔]/.test(String(value)); }
export function leafFields(data: any, path: DataPath = [], result: {path:DataPath; value:any}[] = []) {
  if (Array.isArray(data)) return result;
  if (data !== null && typeof data === 'object') {
    for (const [key,value] of Object.entries(data)) if (!ignored.has(key)) leafFields(value,[...path,key],result);
  } else result.push({path,value:data});
  return result;
}
export function hasElectronicData(data: any) { return electronicGroups(data).length > 0 || leafFields(data).some(field => isCheckboxValue(field.value)); }
export function originalHeaders(data: any, path: DataPath = [], result: {path:DataPath; value:any}[] = []) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return result;
  for (const [key,value] of Object.entries(data)) {
    if (['table_headers','table_columns','columns'].includes(key) && Array.isArray(value)) {
      value.forEach((header,index)=>result.push({path:[...path,key,index],value:header}));
    } else if (!ignored.has(key)) originalHeaders(value,[...path,key],result);
  }
  return result;
}
export function editElectronicValue(data: any, path: DataPath, value: any) {
  const next=JSON.parse(JSON.stringify(data));
  let node=next;
  for(const key of path.slice(0,-1)) node=node[key];
  node[path.at(-1)!]=value;
  if(path.at(-1)==='值' && '核对状态' in node) node.核对状态=/待人工核对|无法判断|看不清/.test(String(value)) ? '待人工核对' : '可确认';
  return next;
}
