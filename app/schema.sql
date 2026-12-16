-- Practice Desk schema. Applied on startup; every statement is idempotent.
create extension if not exists vector;

create table if not exists users (
  id uuid primary key default gen_random_uuid(),
  email text not null unique,            -- stored lower-case
  name text not null,
  password_hash text not null,
  created_at timestamptz not null default now()
);

create table if not exists sessions (
  token_hash bytea primary key,
  user_id uuid not null references users(id) on delete cascade,
  expires_at timestamptz not null
);

create table if not exists firms (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  created_at timestamptz not null default now()
);

create table if not exists firm_members (
  firm_id uuid not null references firms(id) on delete cascade,
  user_id uuid not null references users(id) on delete cascade,
  role text not null check (role in ('owner','admin','accountant')),
  primary key (firm_id, user_id)
);

create table if not exists workspaces (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firms(id) on delete cascade,
  name text not null,
  index_version int not null default 0,  -- bumped whenever the searchable set changes
  created_at timestamptz not null default now(),
  unique (id, firm_id)
);

-- Accountants assigned to a client, and client users of that client.
create table if not exists workspace_members (
  workspace_id uuid not null,
  firm_id uuid not null,
  user_id uuid not null references users(id) on delete cascade,
  role text not null check (role in ('accountant','client')),
  primary key (workspace_id, user_id),
  foreign key (workspace_id, firm_id) references workspaces(id, firm_id) on delete cascade
);

create table if not exists invites (
  token_hash bytea primary key,
  firm_id uuid not null references firms(id) on delete cascade,
  workspace_id uuid,
  email text not null,
  role text not null check (role in ('admin','accountant','client')),
  created_by uuid not null references users(id),
  expires_at timestamptz not null,
  used_at timestamptz
);

-- A document row is also its processing job.
create table if not exists documents (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null,
  workspace_id uuid not null,
  filename text not null,
  mime text not null,
  size_bytes int not null,
  sha256 bytea not null,
  uploaded_by uuid references users(id),
  created_at timestamptz not null default now(),
  status text not null default 'queued' check (status in ('queued','processing','ready','failed')),
  stage text not null default 'extract' check (stage in ('extract','index')),
  attempts int not null default 0,
  run_after timestamptz not null default now(),
  claim_token uuid,
  lease_until timestamptz,
  started_at timestamptz,
  ready_at timestamptz,
  error_code text,
  error_message text,
  simulate_fault text,                   -- demo only: 'extract' or 'index' fails once
  doc_type text,
  page_count int,
  extraction jsonb,
  foreign key (workspace_id, firm_id) references workspaces(id, firm_id) on delete cascade,
  unique (workspace_id, sha256)
);
create index if not exists documents_queue on documents (status, run_after);
create index if not exists documents_firm_started on documents (firm_id, started_at);

create table if not exists blobs (
  document_id uuid primary key references documents(id) on delete cascade,
  bytes bytea not null
);

create table if not exists pages (
  document_id uuid not null references documents(id) on delete cascade,
  page_no int not null,
  firm_id uuid not null,
  workspace_id uuid not null,
  source text not null check (source in ('text','ocr','mixed')),
  rotation int not null default 0,
  width int not null,
  height int not null,
  mean_conf real,
  lines jsonb not null,
  image bytea not null,
  primary key (document_id, page_no)
);

create table if not exists document_events (
  id bigserial primary key,
  document_id uuid not null references documents(id) on delete cascade,
  firm_id uuid not null,
  workspace_id uuid not null,
  at timestamptz not null default clock_timestamp(),
  event text not null,
  stage text,
  attempt int,
  detail text
);
create index if not exists document_events_doc on document_events (document_id, id);

create table if not exists parties (
  id bigserial primary key,
  document_id uuid not null references documents(id) on delete cascade,
  firm_id uuid not null,
  workspace_id uuid not null,
  role text not null check (role in ('seller','buyer','consignee','manufacturer','registrant','register_entry')),
  name text not null,
  norm_name text not null,
  gstin text,
  page_no int not null,
  bbox real[],
  chunk_id bigint,
  source_text text
);
create index if not exists parties_ws_name on parties (workspace_id, norm_name);

create table if not exists chunks (
  id bigserial primary key,
  document_id uuid not null references documents(id) on delete cascade,
  firm_id uuid not null,
  workspace_id uuid not null,
  page_no int not null,
  kind text not null,
  section text not null default '',
  text text not null,
  text_hash text not null,
  bbox real[],
  confidence real,
  embedding vector(256),
  tsv tsvector
);
create index if not exists chunks_ws on chunks (workspace_id);
create index if not exists chunks_tsv on chunks using gin (tsv);

create table if not exists chats (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null,
  workspace_id uuid not null,
  user_id uuid not null references users(id) on delete cascade,
  title text,
  created_at timestamptz not null default now(),
  foreign key (workspace_id, firm_id) references workspaces(id, firm_id) on delete cascade
);

create table if not exists messages (
  id bigserial primary key,
  chat_id uuid not null references chats(id) on delete cascade,
  firm_id uuid not null,
  workspace_id uuid not null,
  role text not null check (role in ('user','assistant')),
  content jsonb not null,
  created_at timestamptz not null default now()
);

create table if not exists answer_cache (
  key bytea primary key,
  firm_id uuid not null,
  workspace_id uuid not null,
  index_version int not null,
  value jsonb not null,
  created_at timestamptz not null default now(),
  hits int not null default 0
);
create index if not exists answer_cache_ws on answer_cache (workspace_id, created_at);
