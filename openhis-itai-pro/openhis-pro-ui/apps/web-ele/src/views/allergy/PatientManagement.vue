<script setup lang="ts">
import { Page } from '@vben/common-ui';
import HospitalPatients from './HospitalPatients.vue';
import { useRetainedPageScroll } from '#/composables/use-retained-page-scroll';
defineOptions({ name: 'AllergyPatients' });
useRetainedPageScroll();
</script>
<template>
  <Page auto-content-height content-class="flex min-h-0 flex-col" title="患者管理" description="统一建档、模拟挂号、查阅患者资料及删除恢复。">
    <HospitalPatients />
  </Page>
</template>
