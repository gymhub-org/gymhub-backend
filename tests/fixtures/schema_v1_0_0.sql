-- Schema (DDL only, no data) created by the startup code of release v1.0.0 on PostgreSQL 17.
-- tests/test_migrations.py upgrades it and compares the result with a new database.

CREATE TABLE public.chat_memories (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    key character varying NOT NULL,
    value text NOT NULL,
    created_at timestamp without time zone NOT NULL,
    updated_at timestamp without time zone NOT NULL
);


CREATE TABLE public.chat_messages (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    role character varying NOT NULL,
    content character varying NOT NULL,
    created_at timestamp without time zone NOT NULL
);


CREATE TABLE public.chat_usage (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    created_at timestamp without time zone NOT NULL,
    window_start timestamp without time zone
);


CREATE TABLE public.daily_health (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    date character varying NOT NULL,
    steps integer NOT NULL,
    floors integer NOT NULL,
    resting_heart_rate integer NOT NULL,
    calories_out integer NOT NULL,
    minutes_sedentary integer NOT NULL,
    minutes_lightly_active integer NOT NULL,
    minutes_fairly_active integer NOT NULL,
    minutes_very_active integer NOT NULL,
    distance_km double precision NOT NULL
);


CREATE TABLE public.exercise_requests (
    id character varying NOT NULL,
    type character varying NOT NULL,
    exercise_name character varying NOT NULL,
    muscle_id character varying,
    muscle_name character varying,
    status character varying,
    rejection_reason character varying,
    exercise_id character varying,
    requested_by_id character varying NOT NULL,
    reviewed_by_id character varying,
    created_at timestamp without time zone,
    reviewed_at timestamp without time zone
);


CREATE TABLE public.exercise_sets (
    id character varying NOT NULL,
    workout_id character varying NOT NULL,
    exercise_id character varying NOT NULL,
    value character varying NOT NULL,
    measurement character varying NOT NULL,
    is_completed boolean NOT NULL
);


CREATE TABLE public.exercises (
    id character varying NOT NULL,
    name character varying NOT NULL,
    muscle_id character varying NOT NULL,
    video_url_1 character varying,
    video_url_2 character varying,
    image_url character varying
);


CREATE TABLE public.fitbit_data (
    id character varying NOT NULL,
    workout_id character varying NOT NULL,
    fitbit_log_id character varying,
    calories integer NOT NULL,
    heart_rate_avg integer NOT NULL,
    duration_ms integer NOT NULL,
    distance_km double precision NOT NULL,
    elevation_gain_m double precision NOT NULL,
    activity_name character varying,
    azm_fat_burn integer NOT NULL,
    azm_cardio integer NOT NULL,
    azm_peak integer NOT NULL,
    has_gps boolean NOT NULL,
    calendar_fix_applied boolean DEFAULT false NOT NULL
);


CREATE TABLE public.muscles (
    id character varying NOT NULL,
    name character varying NOT NULL
);


CREATE TABLE public.sleep_logs (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    fitbit_log_id character varying,
    date character varying NOT NULL,
    start_time timestamp without time zone,
    end_time timestamp without time zone,
    duration_ms integer NOT NULL,
    efficiency integer NOT NULL,
    minutes_asleep integer NOT NULL,
    minutes_awake integer NOT NULL,
    minutes_to_fall_asleep integer NOT NULL,
    time_in_bed integer NOT NULL,
    minutes_deep integer NOT NULL,
    minutes_light integer NOT NULL,
    minutes_rem integer NOT NULL,
    minutes_wake integer NOT NULL,
    is_main_sleep boolean NOT NULL,
    log_type character varying
);


CREATE TABLE public.user_feedback (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    message text NOT NULL,
    rating integer,
    created_at timestamp without time zone
);


CREATE TABLE public.user_tokens (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    selected_calendar_id character varying,
    google_id character varying,
    google_access_token character varying,
    google_refresh_token character varying,
    fitbit_id character varying,
    fitbit_access_token character varying,
    fitbit_refresh_token character varying,
    google_calendar_sync_token character varying
);


CREATE TABLE public.users (
    id character varying NOT NULL,
    email character varying NOT NULL,
    name character varying,
    hashed_password character varying,
    picture_url character varying,
    is_root integer,
    height_cm double precision
);


CREATE TABLE public.weight_logs (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    date character varying NOT NULL,
    weight_kg double precision NOT NULL,
    body_fat_pct double precision,
    created_at timestamp without time zone
);


CREATE TABLE public.workouts (
    id character varying NOT NULL,
    user_id character varying NOT NULL,
    start_time timestamp without time zone NOT NULL,
    end_time timestamp without time zone NOT NULL,
    google_event_id character varying,
    title character varying NOT NULL
);


ALTER TABLE ONLY public.chat_memories
    ADD CONSTRAINT chat_memories_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.chat_usage
    ADD CONSTRAINT chat_usage_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.daily_health
    ADD CONSTRAINT daily_health_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.exercise_requests
    ADD CONSTRAINT exercise_requests_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.exercise_sets
    ADD CONSTRAINT exercise_sets_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.exercises
    ADD CONSTRAINT exercises_name_key UNIQUE (name);


ALTER TABLE ONLY public.exercises
    ADD CONSTRAINT exercises_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.fitbit_data
    ADD CONSTRAINT fitbit_data_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.fitbit_data
    ADD CONSTRAINT fitbit_data_workout_id_key UNIQUE (workout_id);


ALTER TABLE ONLY public.muscles
    ADD CONSTRAINT muscles_name_key UNIQUE (name);


ALTER TABLE ONLY public.muscles
    ADD CONSTRAINT muscles_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.sleep_logs
    ADD CONSTRAINT sleep_logs_fitbit_log_id_key UNIQUE (fitbit_log_id);


ALTER TABLE ONLY public.sleep_logs
    ADD CONSTRAINT sleep_logs_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.weight_logs
    ADD CONSTRAINT uq_weight_log_user_date UNIQUE (user_id, date);


ALTER TABLE ONLY public.user_feedback
    ADD CONSTRAINT user_feedback_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.user_tokens
    ADD CONSTRAINT user_tokens_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.user_tokens
    ADD CONSTRAINT user_tokens_user_id_key UNIQUE (user_id);


ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.weight_logs
    ADD CONSTRAINT weight_logs_pkey PRIMARY KEY (id);


ALTER TABLE ONLY public.workouts
    ADD CONSTRAINT workouts_pkey PRIMARY KEY (id);


CREATE INDEX ix_chat_memories_user_id ON public.chat_memories USING btree (user_id);


CREATE INDEX ix_chat_messages_user_created ON public.chat_messages USING btree (user_id, created_at);


CREATE INDEX ix_chat_usage_user_created ON public.chat_usage USING btree (user_id, created_at);


CREATE INDEX ix_user_feedback_user_id ON public.user_feedback USING btree (user_id);


CREATE UNIQUE INDEX ix_users_email ON public.users USING btree (email);


CREATE INDEX ix_weight_logs_user_id ON public.weight_logs USING btree (user_id);


ALTER TABLE ONLY public.chat_memories
    ADD CONSTRAINT chat_memories_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.chat_usage
    ADD CONSTRAINT chat_usage_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.daily_health
    ADD CONSTRAINT daily_health_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.exercise_requests
    ADD CONSTRAINT exercise_requests_exercise_id_fkey FOREIGN KEY (exercise_id) REFERENCES public.exercises(id) ON DELETE SET NULL;


ALTER TABLE ONLY public.exercise_requests
    ADD CONSTRAINT exercise_requests_muscle_id_fkey FOREIGN KEY (muscle_id) REFERENCES public.muscles(id) ON DELETE SET NULL;


ALTER TABLE ONLY public.exercise_requests
    ADD CONSTRAINT exercise_requests_requested_by_id_fkey FOREIGN KEY (requested_by_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.exercise_requests
    ADD CONSTRAINT exercise_requests_reviewed_by_id_fkey FOREIGN KEY (reviewed_by_id) REFERENCES public.users(id) ON DELETE SET NULL;


ALTER TABLE ONLY public.exercise_sets
    ADD CONSTRAINT exercise_sets_exercise_id_fkey FOREIGN KEY (exercise_id) REFERENCES public.exercises(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.exercise_sets
    ADD CONSTRAINT exercise_sets_workout_id_fkey FOREIGN KEY (workout_id) REFERENCES public.workouts(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.exercises
    ADD CONSTRAINT exercises_muscle_id_fkey FOREIGN KEY (muscle_id) REFERENCES public.muscles(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.fitbit_data
    ADD CONSTRAINT fitbit_data_workout_id_fkey FOREIGN KEY (workout_id) REFERENCES public.workouts(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.sleep_logs
    ADD CONSTRAINT sleep_logs_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.user_feedback
    ADD CONSTRAINT user_feedback_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.user_tokens
    ADD CONSTRAINT user_tokens_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.weight_logs
    ADD CONSTRAINT weight_logs_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


ALTER TABLE ONLY public.workouts
    ADD CONSTRAINT workouts_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
