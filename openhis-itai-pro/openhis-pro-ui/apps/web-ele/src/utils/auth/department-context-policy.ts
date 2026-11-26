const departmentBusinessPaths = [
  '/outpatient/doctor-station', '/inpatient/doctor-station',
  '/outpatient/nurse-station', '/inpatient/nurse-station', '/medical-tech/workstation',
];

export function needsDepartmentContext(path: string): boolean {
  const base = path.split('?')[0]!.split('#')[0]!;
  return departmentBusinessPaths.some(prefix => base === prefix || base.startsWith(`${prefix}/`));
}

export function departmentContextRedirect(path: string, admin: boolean, department: string) {
  return admin && !department && needsDepartmentContext(path)
    ? { path: '/analytics', query: { select_department_for: path }, replace: true }
    : null;
}

export function departmentContextTarget(raw: unknown): string | null {
  return typeof raw === 'string' && raw.startsWith('/') && !raw.startsWith('//') && needsDepartmentContext(raw)
    ? raw : null;
}
