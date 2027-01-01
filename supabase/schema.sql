-- Apply in the Supabase SQL editor. Authentication is provided by Supabase Auth.

create extension if not exists pgcrypto;

create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

create or replace function public.handle_new_auth_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
    insert into public.users (id, email, full_name)
    values (new.id, new.email, new.raw_user_meta_data ->> 'full_name');
    return new;
end;
$$;

create table public.users (
    id uuid primary key references auth.users (id) on delete cascade,
    email text,
    full_name text,
    avatar_url text,
    fcm_token text,
    connected_oauth jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create trigger on_auth_user_created
    after insert on auth.users
    for each row execute function public.handle_new_auth_user();

create table public.life_aspects (
    id smallint primary key check (id between 1 and 8),
    name text not null unique,
    color_hex text not null check (color_hex ~ '^#[0-9A-Fa-f]{6}$'),
    icon_name text not null
);

insert into public.life_aspects (id, name, color_hex, icon_name) values
    (1, 'Career & Work', '#3B82F6', 'work'),
    (2, 'Finance & Wealth', '#10B981', 'payments'),
    (3, 'Health & Fitness', '#EF4444', 'fitness_center'),
    (4, 'Relationships & Love', '#EC4899', 'favorite'),
    (5, 'Personal Growth & Learning', '#8B5CF6', 'school'),
    (6, 'Mindfulness & Spirituality', '#6366F1', 'self_improvement'),
    (7, 'Fun, Travel & Adventure', '#F59E0B', 'flight'),
    (8, 'Environment & Lifestyle', '#14B8A6', 'home')
on conflict (id) do update set
    name = excluded.name,
    color_hex = excluded.color_hex,
    icon_name = excluded.icon_name;

create table public.boards (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users (id) on delete cascade,
    aspect_id smallint references public.life_aspects (id) on delete set null,
    title text not null,
    aspect_ratio text not null default '9:16'
        check (aspect_ratio in ('9:16', '19.5:9', 'custom')),
    background_hex text not null default '#211A2C'
        check (background_hex ~ '^#[0-9A-Fa-f]{6}$'),
    canvas_json jsonb not null default '{"elements":[]}'::jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (user_id, id)
);

create table public.goals (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users (id) on delete cascade,
    aspect_id smallint not null references public.life_aspects (id),
    board_id uuid,
    board_element_id text,
    title text not null,
    description text,
    progress_pct smallint not null default 0 check (progress_pct between 0 and 100),
    target_date date,
    target_count integer check (target_count is null or target_count > 0),
    status text not null default 'not_started'
        check (status in ('not_started', 'in_progress', 'manifested')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (user_id, id),
    foreign key (user_id, board_id)
        references public.boards (user_id, id) on delete set null (board_id)
);

create table public.goal_milestones (
    id uuid primary key default gen_random_uuid(),
    goal_id uuid not null references public.goals (id) on delete cascade,
    title text not null,
    is_completed boolean not null default false,
    due_date date,
    completed_at timestamptz,
    created_at timestamptz not null default now()
);

create table public.habits (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users (id) on delete cascade,
    goal_id uuid,
    aspect_id smallint not null references public.life_aspects (id),
    title text not null,
    frequency_type text not null default 'daily'
        check (frequency_type in ('daily', 'weekly_target', 'specific_days')),
    frequency_config jsonb not null default '{}'::jsonb,
    reminder_time time,
    starts_on date not null default current_date,
    current_streak integer not null default 0 check (current_streak >= 0),
    grace_days smallint not null default 1 check (grace_days between 0 and 7),
    is_active boolean not null default true,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    foreign key (user_id, goal_id)
        references public.goals (user_id, id) on delete set null (goal_id)
);

create table public.habit_logs (
    id uuid primary key default gen_random_uuid(),
    habit_id uuid not null references public.habits (id) on delete cascade,
    log_date date not null default current_date,
    completed boolean not null default true,
    note text,
    created_at timestamptz not null default now(),
    unique (habit_id, log_date)
);

create table public.bucket_list (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users (id) on delete cascade,
    aspect_id smallint not null references public.life_aspects (id),
    title text not null,
    description text,
    image_url text,
    estimated_budget numeric(12, 2) check (estimated_budget is null or estimated_budget >= 0),
    target_year smallint check (target_year is null or target_year between 1900 and 9999),
    board_id uuid,
    board_element_id text,
    is_manifested boolean not null default false,
    manifested_date date,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    foreign key (user_id, board_id)
        references public.boards (user_id, id) on delete set null (board_id)
);

create index boards_user_id_idx on public.boards (user_id);
create index goals_user_id_idx on public.goals (user_id);
create index goal_milestones_goal_id_idx on public.goal_milestones (goal_id);
create index habits_user_id_idx on public.habits (user_id);
create index habit_logs_habit_date_idx on public.habit_logs (habit_id, log_date desc);
create index bucket_list_user_id_idx on public.bucket_list (user_id);

create trigger users_set_updated_at before update on public.users
    for each row execute function public.set_updated_at();
create trigger boards_set_updated_at before update on public.boards
    for each row execute function public.set_updated_at();
create trigger goals_set_updated_at before update on public.goals
    for each row execute function public.set_updated_at();
create trigger habits_set_updated_at before update on public.habits
    for each row execute function public.set_updated_at();
create trigger bucket_list_set_updated_at before update on public.bucket_list
    for each row execute function public.set_updated_at();

alter table public.users enable row level security;
alter table public.life_aspects enable row level security;
alter table public.boards enable row level security;
alter table public.goals enable row level security;
alter table public.goal_milestones enable row level security;
alter table public.habits enable row level security;
alter table public.habit_logs enable row level security;
alter table public.bucket_list enable row level security;

create policy "Users can view their own profile"
    on public.users for select to authenticated using ((select auth.uid()) = id);
create policy "Users can update their own profile"
    on public.users for update to authenticated using ((select auth.uid()) = id)
    with check ((select auth.uid()) = id);
create policy "Life aspects are readable by authenticated users"
    on public.life_aspects for select to authenticated using (true);

create policy "Users manage their own boards"
    on public.boards for all to authenticated
    using ((select auth.uid()) = user_id)
    with check ((select auth.uid()) = user_id);
create policy "Users manage their own goals"
    on public.goals for all to authenticated
    using ((select auth.uid()) = user_id)
    with check ((select auth.uid()) = user_id);
create policy "Users manage milestones for their goals"
    on public.goal_milestones for all to authenticated
    using (exists (
        select 1 from public.goals
        where goals.id = goal_milestones.goal_id and goals.user_id = (select auth.uid())
    ))
    with check (exists (
        select 1 from public.goals
        where goals.id = goal_milestones.goal_id and goals.user_id = (select auth.uid())
    ));
create policy "Users manage their own habits"
    on public.habits for all to authenticated
    using ((select auth.uid()) = user_id)
    with check ((select auth.uid()) = user_id);
create policy "Users manage logs for their habits"
    on public.habit_logs for all to authenticated
    using (exists (
        select 1 from public.habits
        where habits.id = habit_logs.habit_id and habits.user_id = (select auth.uid())
    ))
    with check (exists (
        select 1 from public.habits
        where habits.id = habit_logs.habit_id and habits.user_id = (select auth.uid())
    ));
create policy "Users manage their own bucket list"
    on public.bucket_list for all to authenticated
    using ((select auth.uid()) = user_id)
    with check ((select auth.uid()) = user_id);

insert into storage.buckets (id, name, public, file_size_limit)
values
    ('user-assets', 'user-assets', false, 52428800),
    ('user-audio', 'user-audio', false, 10485760)
on conflict (id) do update set public = false, file_size_limit = excluded.file_size_limit;

create policy "Users read their own Nufold assets"
    on storage.objects for select to authenticated
    using (
        bucket_id in ('user-assets', 'user-audio')
        and (storage.foldername(name))[1] = (select auth.uid())::text
    );
create policy "Users upload their own Nufold assets"
    on storage.objects for insert to authenticated
    with check (
        bucket_id in ('user-assets', 'user-audio')
        and (storage.foldername(name))[1] = (select auth.uid())::text
    );
create policy "Users update their own Nufold assets"
    on storage.objects for update to authenticated
    using (
        bucket_id in ('user-assets', 'user-audio')
        and (storage.foldername(name))[1] = (select auth.uid())::text
    )
    with check (
        bucket_id in ('user-assets', 'user-audio')
        and (storage.foldername(name))[1] = (select auth.uid())::text
    );
create policy "Users delete their own Nufold assets"
    on storage.objects for delete to authenticated
    using (
        bucket_id in ('user-assets', 'user-audio')
        and (storage.foldername(name))[1] = (select auth.uid())::text
    );
