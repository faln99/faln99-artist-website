-- FALN99 private application tables for Supabase PostgreSQL.
-- Run in Supabase SQL Editor as the project database owner.
-- No anon/authenticated policies are created. Backend connects with its private DB URL.

CREATE TABLE IF NOT EXISTS public.faln99_documents (
    document_key TEXT PRIMARY KEY,
    payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.faln99_analytics_daily (
    day TEXT NOT NULL,
    event_type TEXT NOT NULL,
    item_id TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    count BIGINT NOT NULL DEFAULT 0 CHECK (count >= 0),
    PRIMARY KEY (day, event_type, item_id, label)
);

CREATE INDEX IF NOT EXISTS idx_faln99_analytics_day
    ON public.faln99_analytics_daily(day);

ALTER TABLE public.faln99_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.faln99_analytics_daily ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.faln99_documents FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.faln99_analytics_daily FROM PUBLIC, anon, authenticated;
