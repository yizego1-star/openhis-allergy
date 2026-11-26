import { datePart, effectiveDateRecord } from './page-date';
import type { DatedRecord, DateOverrides } from './page-date';
const keys=['test_date','test_datetime','test_time','report_date','report_datetime','examination_date','检查日期','检查时间','检测日期','检测时间','报告日期','报告时间','检验日期','检验时间','日期','date','datetime'];
export function examDate(record:DatedRecord,overrides:DateOverrides):string|null|undefined {
 const current=effectiveDateRecord(record,overrides),data=current.data;
 if(overrides[record.record_id]?.action==='exclude')return undefined;
 const isExam=current.kind==='test' || ['test_name','检查名称','检查项目','report_title'].some(k=>k in data)
  || (Array.isArray(data.rows) && data.rows.some(row=>/检查|试验|肺功能|一氧化氮/u.test(String(row?.区段 || ''))));
 if(!isExam)return undefined;
 const date=[current.occurred_at_candidate,...keys.map(k=>data[k])].find(value=>datePart(value));
 return typeof date==='string'?date:null;
}
