-- Skema tabel Supabase PostgreSQL untuk Smart Parking Hybrid AI
-- Jalankan di Supabase SQL Editor saat integrasi cloud siap.

create table if not exists public.camera_observations (
    observation_id text primary key,
    camera_id text not null,
    observed_at timestamptz not null,
    model_name text,
    inference_ms double precision,
    created_at timestamptz not null default now()
);

create table if not exists public.slot_observations (
    id bigint generated always as identity primary key,
    observation_id text not null references public.camera_observations(observation_id) on delete cascade,
    camera_id text not null,
    slot_id text not null,
    prediction text not null check (prediction in ('EMPTY', 'OCCUPIED')),
    confidence double precision not null,
    observed_at timestamptz not null,
    created_at timestamptz not null default now()
);

create index if not exists idx_slot_observations_cam_slot_time
    on public.slot_observations (camera_id, slot_id, observed_at desc);

create table if not exists public.ir_events (
    id bigint generated always as identity primary key,
    event_id bigint not null,
    event_type text not null check (event_type in ('ENTRY', 'EXIT')),
    sensor_id text not null,
    event_timestamp timestamptz not null,
    status text not null,
    accepted boolean not null default true,
    created_at timestamptz not null default now()
);

create index if not exists idx_ir_events_time
    on public.ir_events (event_timestamp desc);

-- State runtime persisten untuk deployment stateless (Vercel Fluid Compute):
-- menyimpan koordinat ROI aktif, telemetri ESP32 terakhir, & frame terbaru.
create table if not exists public.app_runtime_state (
    state_key text primary key,
    payload jsonb not null,
    updated_at timestamptz not null default now()
);

-- Aktifkan Row Level Security agar client publik (anon) tidak bisa baca/tulis langsung
alter table public.camera_observations enable row level security;
alter table public.slot_observations enable row level security;
alter table public.ir_events enable row level security;
alter table public.app_runtime_state enable row level security;

-- Beri hak akses penuh ke service_role (dipakai oleh backend FastAPI, bukan ESP32)
grant usage on schema public to service_role;
grant select, insert, update, delete on table
    public.camera_observations,
    public.slot_observations,
    public.ir_events,
    public.app_runtime_state
    to service_role;
grant usage, select on all sequences in schema public to service_role;
