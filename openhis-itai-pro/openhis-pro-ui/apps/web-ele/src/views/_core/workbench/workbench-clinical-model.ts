import type { WorkbenchGroupConfig, WorkbenchGroupView, WorkbenchShortcutItem } from './workbench-types';
import type { MenuRecordRaw } from '@vben/types';

const stationNames = new Set([
  'OutpatientDoctorStation', 'InpatientDoctorStation',
  'OutpatientNurseStation', 'InpatientNurseStation', 'MedicalTechWorkstation',
]);
const clinicalPaths = new Set([
  '/allergy/workstation', '/allergy/department', '/allergy/patients',
  '/allergy/immunotherapy', '/allergy/followup', '/allergy/catalog', '/allergy/case-review',
]);
const workstationConfig: WorkbenchGroupConfig = {
  id: 'workstation', title: '工作站', subtitle: '', icon: 'lucide:layout-grid',
  accentColor: '#0066e6', accentGradient: 'linear-gradient(135deg, #3b82f6, #0066e6)',
  iconBgColors: ['#eff6ff'], iconColors: ['#0066e6'], menuCodes: [],
};

export interface ClinicalWorkbenchActor {
  doctor?: boolean;
  nurse?: boolean;
  is_admin?: boolean;
  can_review?: boolean;
}

/** One canonical route per responsibility; native station permissions are not inferred. */
export function clinicalWorkbenchItems(actor?: ClinicalWorkbenchActor | null): WorkbenchShortcutItem[] {
  if (!actor || !(actor.doctor || actor.nurse || actor.is_admin)) return [];
  const tools = [
    ['AllergyPatients', '患者管理', '/allergy/patients', 'lucide:users'],
    ['AllergyImmunotherapy', '脱敏记录', '/allergy/immunotherapy', 'lucide:syringe'],
    ['AllergyFollowup', '随访管理', '/allergy/followup', 'lucide:calendar-check'],
    ['AllergyDepartment', '过敏专科资料', '/allergy/department', 'lucide:folder-open'],
    ...(actor.can_review ? [['AllergyCaseReview', '病例审核', '/allergy/case-review', 'lucide:clipboard-check']] : []),
  ];
  return tools.map(([routeName, title, path, icon]) => ({
    routeName: routeName!, title: title!, path: path!, icon,
    groupId: 'workstation', accentColor: '#0066e6', cardTint: '#eff6ff',
    iconBgColor: '#eff6ff', iconColor: '#0066e6',
    iconGradient: 'linear-gradient(135deg, #eff6ff, #dbeafe)',
  }));
}

const pathKey = (path: string) => path.split('?')[0]!.replace(/\/$/, '');

/** Merge into the actual workbench grid, not a second navigation layer. */
export function mergeClinicalWorkbench(
  groups: WorkbenchGroupView[], extras: WorkbenchShortcutItem[], keyword = '',
): WorkbenchGroupView[] {
  const seen = new Set<string>();
  const stations: WorkbenchShortcutItem[] = [];
  const others: WorkbenchGroupView[] = [];
  for (const group of groups) {
    const items: WorkbenchShortcutItem[] = [];
    for (const item of group.items) {
      const key = pathKey(item.path);
      if (clinicalPaths.has(key) || seen.has(key)) continue;
      seen.add(key);
      if (stationNames.has(item.routeName) || group.config.id === 'workstation') {
        stations.push({ ...item, groupId: 'workstation' });
      } else items.push(item);
    }
    if (items.length) others.push({ ...group, items });
  }
  for (const item of extras) {
    const key = pathKey(item.path);
    if (seen.has(key)) continue;
    seen.add(key);
    stations.push({ ...item, groupId: 'workstation' });
  }
  const merged = stations.length ? [{ config: workstationConfig, items: stations }, ...others] : others;
  const needle = keyword.trim().toLowerCase();
  return merged.map(group => ({
    ...group, items: group.items.filter(item => !needle || item.title.toLowerCase().includes(needle)),
  })).filter(group => group.items.length);
}

/** Header navigation reuses the canonical workbench tools and existing actor permissions. */
export function clinicalHeaderMenus(menus:MenuRecordRaw[],actor:ClinicalWorkbenchActor|null):MenuRecordRaw[] {
  const groupPath='/allergy';
  const ownedPaths=new Set([groupPath,...clinicalPaths]);
  function clean(items:MenuRecordRaw[]):MenuRecordRaw[] {
    return items.flatMap(item=>{
      if(ownedPaths.has(item.path))return [];
      const children=item.children?clean(item.children):undefined;
      if(item.children?.length && !children?.length)return [];
      return [{...item,...(children?{children}:{})}];
    });
  }
  const result=clean(menus),tools=clinicalWorkbenchItems(actor);
  if(!tools.length)return result;
  const group:MenuRecordRaw={path:groupPath,name:'过敏科工具',icon:'lucide:stethoscope',children:tools.map(item=>({
    path:item.path,name:item.title,icon:item.icon,parent:groupPath,parents:[groupPath],
  }))};
  const station=result.findIndex(item=>item.path==='/outpatient/doctor-station');
  result.splice(station<0?Math.min(1,result.length):station+1,0,group);
  return result;
}

/** Keep the outpatient station in one tab; unrelated business policy is untouched. */
export function retainClinicalStation<T extends {path?:string;meta?:Record<string,any>;children?:T[]}>(routes:T[]):T[] {
  return routes.map(route=>({...route,
    ...(route.path==='/outpatient/doctor-station'?{meta:{...route.meta,keepAlive:true,fullPathKey:false}}:{}),
    ...(route.children?{children:retainClinicalStation(route.children)}:{}),
  }));
}
