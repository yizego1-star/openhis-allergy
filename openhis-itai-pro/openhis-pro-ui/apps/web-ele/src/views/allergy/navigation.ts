import type { LocationQuery } from 'vue-router';

/** Resolve old embedded-tool bookmarks before a page/tab is created. */
export function legacyAllergyLocation(query: LocationQuery): { path: string; query: LocationQuery } | null {
  const owners: Record<string, string> = {
    hospital: '/allergy/patients', ait: '/allergy/immunotherapy',
    followup: '/allergy/followup', catalog: '/allergy/department',
    workbench: '/analytics', patients: '/allergy/department',
  };
  const path = query.patient_id ? '/allergy/patients' : owners[String(query.view)];
  if (!path) return null;
  const cleanQuery = { ...query };
  delete cleanQuery.view;
  if (query.view === 'catalog' && !query.patient_id) cleanQuery.section = 'catalog';
  return { path, query: cleanQuery };
}
