-- FastAPI validates patient writes, confirmation, and audit events before mirroring them.
-- The Data API exposes read access to an authenticated owner or linked caregiver only.
CREATE SCHEMA IF NOT EXISTS caresaar_private;
ALTER FUNCTION public.user_can_access_patient(UUID) SET SCHEMA caresaar_private;
ALTER FUNCTION caresaar_private.user_can_access_patient(UUID) SET search_path = '';
REVOKE ALL ON SCHEMA caresaar_private FROM PUBLIC, anon;
GRANT USAGE ON SCHEMA caresaar_private TO authenticated;
REVOKE EXECUTE ON FUNCTION caresaar_private.user_can_access_patient(UUID) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION caresaar_private.user_can_access_patient(UUID) TO authenticated;

REVOKE ALL ON TABLE public.patients, public.caregivers, public.consultations,
    public.prescriptions, public.medications, public.medication_schedules,
    public.reminder_events, public.notification_attempts, public.audit_events
    FROM PUBLIC, anon, authenticated;

GRANT SELECT ON TABLE public.patients, public.caregivers, public.consultations,
    public.prescriptions, public.medications, public.medication_schedules,
    public.reminder_events, public.notification_attempts, public.audit_events TO authenticated;

GRANT SELECT, INSERT, UPDATE ON TABLE public.patients, public.caregivers, public.consultations,
    public.prescriptions, public.medications, public.medication_schedules,
    public.reminder_events, public.notification_attempts, public.audit_events TO service_role;

DROP POLICY patients_insert_policy ON public.patients;
DROP POLICY patients_update_policy ON public.patients;
ALTER POLICY patients_select_policy ON public.patients TO authenticated;
ALTER POLICY notification_attempts_select_policy ON public.notification_attempts TO authenticated;
ALTER POLICY audit_events_select_policy ON public.audit_events TO authenticated;

DROP POLICY caregivers_policy ON public.caregivers;
DROP POLICY consultations_policy ON public.consultations;
DROP POLICY prescriptions_policy ON public.prescriptions;
DROP POLICY medications_policy ON public.medications;
DROP POLICY medication_schedules_policy ON public.medication_schedules;
DROP POLICY reminder_events_policy ON public.reminder_events;

CREATE POLICY caregivers_select_policy ON public.caregivers FOR SELECT TO authenticated
    USING (caresaar_private.user_can_access_patient(patient_id));
CREATE POLICY consultations_select_policy ON public.consultations FOR SELECT TO authenticated
    USING (caresaar_private.user_can_access_patient(patient_id));
CREATE POLICY prescriptions_select_policy ON public.prescriptions FOR SELECT TO authenticated
    USING (caresaar_private.user_can_access_patient(patient_id));
CREATE POLICY medications_select_policy ON public.medications FOR SELECT TO authenticated
    USING (caresaar_private.user_can_access_patient(patient_id));
CREATE POLICY medication_schedules_select_policy ON public.medication_schedules FOR SELECT TO authenticated
    USING (caresaar_private.user_can_access_patient(patient_id));
CREATE POLICY reminder_events_select_policy ON public.reminder_events FOR SELECT TO authenticated
    USING (caresaar_private.user_can_access_patient(patient_id));
