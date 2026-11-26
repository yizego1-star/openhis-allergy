"""Atomic local schema upgrade; no clinical rows or historical evidence rewritten.

The native Flyway V47 remains the canonical business schema migration. This
wrapper additionally records the exact additive shape transition for installations
with reversible agent evidence. Run only during a quiet deployment window.
"""
from pathlib import Path

from clinic_app.native import sql_json


def migration_sql():
    root = Path(__file__).resolve().parents[2]
    native = root / 'openhis-itai-pro/openhis-health-opensource/whale-health/health-infrastructure/src/main/resources/db/migration/health/V47__encounter_diagnosis_verification_status.sql'
    evidence = Path(__file__).with_name('agent_reversal.sql').read_text()
    # Install only the additive compatibility helpers, not table registration or
    # unrelated functions/triggers. Everything commits with the column change.
    helpers = evidence[evidence.index('CREATE TABLE IF NOT EXISTS openhis_agent_schema_migration'):evidence.index('CREATE OR REPLACE FUNCTION openhis_agent_bind')]
    return """BEGIN; SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='15s';
LOCK TABLE adm_encounter_diagnosis IN ACCESS EXCLUSIVE MODE;
""" + helpers + """
CREATE TEMP TABLE diagnosis_shape_before ON COMMIT DROP AS
 SELECT md5(string_agg(attname||':'||atttypid||':'||atttypmod,',' ORDER BY attnum)) AS shape
 FROM pg_attribute WHERE attrelid='adm_encounter_diagnosis'::regclass AND attnum>0 AND NOT attisdropped;
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM openhis_agent_table WHERE table_oid='adm_encounter_diagnosis'::regclass
   AND shape=(SELECT shape FROM diagnosis_shape_before)) THEN
  RAISE EXCEPTION 'Diagnosis capture registry does not match actual schema';
 END IF;
END $$;
""" + native.read_text() + """
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid='adm_encounter_diagnosis'::regclass
   AND attname='verification_status_enum' AND atttypid='integer'::regtype
   AND NOT attnotnull AND NOT atthasdef AND NOT attisdropped) THEN
  RAISE EXCEPTION 'Unexpected diagnosis verification column contract';
 END IF;
 IF (SELECT shape FROM diagnosis_shape_before) IS DISTINCT FROM (
    SELECT md5(string_agg(attname||':'||atttypid||':'||atttypmod,',' ORDER BY attnum))
    FROM pg_attribute WHERE attrelid='adm_encounter_diagnosis'::regclass
     AND attnum>0 AND NOT attisdropped AND attname<>'verification_status_enum')
    AND NOT EXISTS(SELECT 1 FROM openhis_agent_schema_migration
      WHERE table_oid='adm_encounter_diagnosis'::regclass AND to_shape=(SELECT shape FROM diagnosis_shape_before)
        AND migration='diagnosis-verification-v47') THEN
  RAISE EXCEPTION 'Unsupported schema transition';
 END IF;
END $$;
INSERT INTO openhis_agent_schema_migration(table_oid,from_shape,to_shape,null_columns,migration)
 SELECT 'adm_encounter_diagnosis'::regclass, b.shape,
   md5(string_agg(a.attname||':'||a.atttypid||':'||a.atttypmod,',' ORDER BY a.attnum)),
   '{"verification_status_enum":null}'::jsonb,'diagnosis-verification-v47'
 FROM diagnosis_shape_before b CROSS JOIN pg_attribute a
 WHERE a.attrelid='adm_encounter_diagnosis'::regclass AND a.attnum>0 AND NOT a.attisdropped
 GROUP BY b.shape
 HAVING b.shape<>md5(string_agg(a.attname||':'||a.atttypid||':'||a.atttypmod,',' ORDER BY a.attnum))
 ON CONFLICT DO NOTHING;
UPDATE openhis_agent_table SET shape=(SELECT md5(string_agg(attname||':'||atttypid||':'||atttypmod,',' ORDER BY attnum))
 FROM pg_attribute WHERE attrelid='adm_encounter_diagnosis'::regclass AND attnum>0 AND NOT attisdropped)
 WHERE table_oid='adm_encounter_diagnosis'::regclass;
COMMIT;
SELECT jsonb_build_object('migration','diagnosis-verification-v47','clinical_rows_updated',0);
"""


if __name__ == '__main__':
    print(sql_json(migration_sql()))
