-- B245: the Tenderator's agency count, feed and matches count each check whether an agency call is a
-- Funding & Tenders Portal copy by comparing upper(topic_id) with the topic in its link. With no index on
-- that expression the check read all 6,150 F&T proposals for every agency call (713,350 comparisons,
-- 2.9 s on each of the three calls a dashboard load makes). The index serves the NOT EXISTS lookup in
-- _AGENCY_NOT_FT_COPY (api/v2/funding/opportunities.py), whose predicate it matches.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ftcp_upper_topic_id
    ON public.ft_calls_for_proposals (upper(topic_id))
    WHERE NOT is_test;
