<script setup lang="ts">
import { Page } from '@vben/common-ui';
import NativeSpecialtyRegister from './NativeSpecialtyRegister.vue';
defineProps<{ mode: 'ait' | 'followup' }>();
</script>
<template>
  <Page :title="mode === 'ait' ? '脱敏记录' : '随访管理'" description="统一查阅已发布历史与系统新记录；新增记录在医生站完成，历史更正在患者资料中核查。">
    <NativeSpecialtyRegister :mode="mode" />
  </Page>
</template>
