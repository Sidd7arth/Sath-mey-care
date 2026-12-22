BEGIN;

SET LOCAL ROLE service_role;
INSERT INTO public.patients (id, owner_user_id, display_name) VALUES
    ('10000000-0000-4000-8000-000000000001', '10000000-0000-4000-8000-000000000002', 'Synthetic owner'),
    ('10000000-0000-4000-8000-000000000003', '10000000-0000-4000-8000-000000000004', 'Synthetic other');
INSERT INTO public.caregivers (patient_id, caregiver_user_id, display_name, phone_e164) VALUES
    ('10000000-0000-4000-8000-000000000001', '10000000-0000-4000-8000-000000000005', 'Synthetic caregiver', '+910000000000');
INSERT INTO public.consultations (id, patient_id) VALUES
    ('20000000-0000-4000-8000-000000000001', '10000000-0000-4000-8000-000000000001');
INSERT INTO public.prescriptions (id, patient_id, consultation_id) VALUES
    ('30000000-0000-4000-8000-000000000001', '10000000-0000-4000-8000-000000000001', '20000000-0000-4000-8000-000000000001');
INSERT INTO public.medications (id, patient_id, prescription_id, name) VALUES
    ('40000000-0000-4000-8000-000000000001', '10000000-0000-4000-8000-000000000001', '30000000-0000-4000-8000-000000000001', 'Synthetic medicine');
INSERT INTO public.medication_schedules (id, patient_id, medication_id, frequency) VALUES
    ('50000000-0000-4000-8000-000000000001', '10000000-0000-4000-8000-000000000001', '40000000-0000-4000-8000-000000000001', 'daily');
INSERT INTO public.reminder_events (id, patient_id, schedule_id, scheduled_at_utc, scheduled_local_time, idempotency_key) VALUES
    ('60000000-0000-4000-8000-000000000001', '10000000-0000-4000-8000-000000000001', '50000000-0000-4000-8000-000000000001', now(), '08:00', 'synthetic');
INSERT INTO public.notification_attempts (reminder_event_id, request_status, idempotency_key) VALUES
    ('60000000-0000-4000-8000-000000000001', 'ACCEPTED', 'synthetic');
INSERT INTO public.audit_events (patient_id, entity_id, entity_type, action) VALUES
    ('10000000-0000-4000-8000-000000000001', '50000000-0000-4000-8000-000000000001', 'schedule', 'synthetic');

SET LOCAL ROLE authenticated;
DO $$
DECLARE
    test_user UUID;
    test_table TEXT;
    visible BIGINT;
    expected BIGINT;
BEGIN
    FOREACH test_user IN ARRAY ARRAY[
        '10000000-0000-4000-8000-000000000002'::UUID,
        '10000000-0000-4000-8000-000000000005'::UUID,
        '10000000-0000-4000-8000-000000000006'::UUID
    ] LOOP
        PERFORM set_config('request.jwt.claim.sub', test_user::TEXT, TRUE);
        expected := CASE WHEN right(test_user::TEXT, 1) = '6' THEN 0 ELSE 1 END;
        FOREACH test_table IN ARRAY ARRAY['patients', 'caregivers', 'consultations', 'prescriptions',
            'medications', 'medication_schedules', 'reminder_events', 'notification_attempts', 'audit_events'] LOOP
            EXECUTE format('SELECT count(*) FROM public.%I', test_table) INTO visible;
            IF visible <> expected THEN
                RAISE EXCEPTION 'Unexpected % visibility for %: expected %, found %', test_table, test_user, expected, visible;
            END IF;
            IF has_table_privilege('authenticated', 'public.' || test_table, 'INSERT,UPDATE,DELETE,TRUNCATE') THEN
                RAISE EXCEPTION 'Authenticated role has a write grant on %', test_table;
            END IF;
            IF has_table_privilege('anon', 'public.' || test_table, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE') THEN
                RAISE EXCEPTION 'Anonymous role has a data grant on %', test_table;
            END IF;
        END LOOP;
    END LOOP;
END;
$$;

ROLLBACK;
