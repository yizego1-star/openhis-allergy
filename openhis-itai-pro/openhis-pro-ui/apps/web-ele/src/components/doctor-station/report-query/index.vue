<script setup lang="ts">
import type { LisPacsReportItem } from '#/api/basic/lis-pacs-report';

import { computed, ref, watch } from 'vue';

import { ElButton, ElEmpty, ElMessage, ElSpace, ElTable, ElTableColumn, ElTag } from 'element-plus';

import { listLisPacsReportByEncounterApi } from '#/api/basic/lis-pacs-report';
import SimulationResultsPanel from '#/views/allergy/workflow/SimulationResultsPanel.vue';

defineOptions({ name: 'DoctorStationReportQuery' });

const props = withDefaults(
  defineProps<{
    encounterId?: string;
    patientId?: string;
    /** 门诊默认；住院医生站传 inpatient（预留联调差异） */
    stationScope?: 'inpatient' | 'outpatient';
  }>(),
  {
    encounterId: '',
    patientId: '',
    stationScope: 'outpatient',
  },
);

const loading = ref(false);
const rows = ref<LisPacsReportItem[]>([]);
const reportError = ref('');
const simulationRef=ref<InstanceType<typeof SimulationResultsPanel>|null>(null);
let sequence=0;

const contextReady = computed(
  () => Boolean(props.encounterId?.trim()) && Boolean(props.patientId?.trim()),
);

function dispatchLabel(status?: string) {
  if (status === 'sent') {
    return { text: '已外发', type: 'success' as const };
  }
  if (status === 'failed') {
    return { text: '外发失败', type: 'danger' as const };
  }
  return { text: '未外发', type: 'info' as const };
}

function openReport(row: LisPacsReportItem) {
  const url = row.reportPdfUrl?.trim();
  if (!url) {
    ElMessage.warning('未配置报告地址');
    return;
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

async function reload() {
  const current=++sequence;
  reportError.value='';
  if (!contextReady.value) {
    rows.value = [];
    return;
  }
  loading.value = true;
  try {
    const res = await listLisPacsReportByEncounterApi(props.encounterId);
    if(current!==sequence)return;
    const list = Array.isArray(res) ? res : ((res as { data?: LisPacsReportItem[] })?.data ?? []);
    rows.value = (list ?? []).map((row) => ({
      ...row,
      serviceRequestId:
        row.serviceRequestId !== undefined && row.serviceRequestId !== null
          ? String(row.serviceRequestId)
          : undefined,
    }));
  } catch (error) {
    if(current!==sequence)return;
    rows.value = [];
    reportError.value='外部 LIS/PACS 报告接口暂不可用，请联系管理员核查；本地模拟报告不受影响。';
  } finally {
    if(current===sequence)loading.value = false;
  }
}

function reloadAll(){void simulationRef.value?.reload();return reload();}
defineExpose({ reload:reloadAll });

watch(
  () => [props.encounterId, props.patientId, props.stationScope] as const,
  () => {
    void reload();
  },
  { immediate: true },
);
</script>

<template>
  <div class="doctor-report-query flex h-full min-h-0 flex-col overflow-hidden p-2">
    <!-- Station attributes constrain the frame; this inner region owns scrolling. -->
    <div
      class="doctor-report-scroll min-h-0 min-w-0 flex-1 overflow-auto"
      role="region"
      aria-label="检查报告内容"
      tabindex="0"
    >
      <ElEmpty v-if="!contextReady" description="请先选择患者以查询报告。" />
      <template v-else>
        <SimulationResultsPanel v-if="stationScope==='outpatient'" ref="simulationRef" :encounter-id="encounterId" />
        <div class="mb-2 flex items-center justify-between">
          <span class="text-sm text-[var(--el-text-color-secondary)]">
            外部 LIS/PACS 报告（独立于上方手工模拟结果）
          </span>
          <ElButton size="small" :loading="loading" @click="reloadAll">刷新</ElButton>
        </div>
        <p v-if="reportError" class="mb-2 text-sm text-[var(--el-color-warning)]" role="status">{{reportError}}</p>
        <ElTable v-loading="loading" :data="rows" stripe :max-height="320" empty-text="暂无外部 LIS/PACS 报告">
          <ElTableColumn prop="systemLabel" label="类型" width="80" align="center" />
          <ElTableColumn prop="activityBusNo" label="项目编码" width="140" show-overflow-tooltip />
          <ElTableColumn prop="activityName" label="项目名称" min-width="160" show-overflow-tooltip />
          <ElTableColumn prop="applyNo" label="申请单号" width="180" show-overflow-tooltip />
          <ElTableColumn label="外发状态" width="100" align="center">
            <template #default="{ row }">
              <ElTag :type="dispatchLabel(row.dispatchStatus).type" size="small" effect="plain">
                {{ dispatchLabel(row.dispatchStatus).text }}
              </ElTag>
            </template>
          </ElTableColumn>
          <ElTableColumn prop="authoredTime" label="开立时间" width="170" show-overflow-tooltip />
          <ElTableColumn label="操作" width="110" align="center" fixed="right">
            <template #default="{ row }">
              <ElSpace>
                <ElButton type="primary" link :disabled="!row.reportPdfUrl" @click="openReport(row)">
                  打开报告
                </ElButton>
              </ElSpace>
            </template>
          </ElTableColumn>
        </ElTable>
      </template>
    </div>
  </div>
</template>

<style scoped>
.doctor-report-scroll {
  scrollbar-gutter: stable;
}
</style>
