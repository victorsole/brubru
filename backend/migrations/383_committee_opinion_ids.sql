-- 383: /eesc/opinions and /cor/opinions now give the register's own id, and still answer the ids
-- economy_items gave before (the lowest is 489016). The registers' sequences run up with every
-- upsert (EESC at 322858 on 27 Dec 2026), so move them clear of that range.
-- Apply any time; before the EESC sequence reaches 489016.
SELECT setval('public.eu_eesc_opinions_id_seq', GREATEST(100000000, (SELECT max(id) FROM public.eu_eesc_opinions)));
SELECT setval('public.eu_cor_opinions_id_seq', GREATEST(100000000, (SELECT max(id) FROM public.eu_cor_opinions)));
