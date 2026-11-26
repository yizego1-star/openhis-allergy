<script setup lang="ts">
import { useRetainedPageScroll } from '#/composables/use-retained-page-scroll';
import SpecialtyRegisterPage from './SpecialtyRegisterPage.vue';
defineOptions({name:'AllergyFollowup'});
useRetainedPageScroll();
</script>
<template><SpecialtyRegisterPage mode="followup"/></template>
