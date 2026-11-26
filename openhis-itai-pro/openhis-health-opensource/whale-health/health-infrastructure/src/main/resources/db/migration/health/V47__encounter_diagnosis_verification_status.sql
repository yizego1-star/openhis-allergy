-- Preserve legacy uncertainty: no backfill and no column DEFAULT.
ALTER TABLE adm_encounter_diagnosis ADD COLUMN IF NOT EXISTS verification_status_enum integer;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='adm_encounter_diagnosis'::regclass
        AND conname='ck_encounter_diagnosis_verification_status') THEN
        ALTER TABLE adm_encounter_diagnosis ADD CONSTRAINT ck_encounter_diagnosis_verification_status
            CHECK (verification_status_enum BETWEEN 1 AND 6);
    END IF;
END $$;
COMMENT ON COLUMN adm_encounter_diagnosis.verification_status_enum IS
    '1=unconfirmed,2=provisional,3=differential,4=confirmed,5=refuted,6=entered-in-error; NULL=legacy not recorded';
