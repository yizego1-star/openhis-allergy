<script setup lang="ts">
import { useRetainedPageScroll } from '#/composables/use-retained-page-scroll';
import SpecialtyRegisterPage from './SpecialtyRegisterPage.vue';
defineOptions({name:'AllergyImmunotherapy'});
useRetainedPageScroll();
</script>
<template><SpecialtyRegisterPage mode="ait"/></template>
