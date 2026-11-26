WITH single_service AS (
    SELECT tenant_id, schedule_id, MIN(actor_id) AS healthcare_service_id
    FROM wkf_schedule_actor
    WHERE actor_type = 30
      AND NOT is_deleted
      AND actor_id IS NOT NULL
    GROUP BY tenant_id, schedule_id
    HAVING COUNT(DISTINCT actor_id) = 1
)
UPDATE wkf_schedule AS schedule
SET healthcare_service_id = single_service.healthcare_service_id
FROM single_service
WHERE schedule.id = single_service.schedule_id
  AND schedule.tenant_id IS NOT DISTINCT FROM single_service.tenant_id
  AND schedule.healthcare_service_id IS NULL
  AND NOT schedule.is_deleted;
