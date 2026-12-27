-- The list of removals carried out (T5; directions 197 and 278), for the off-site copy to write beside each copy.
-- One function writes it, under the lock that every removal takes its number under (migration 0279). It changes nothing.
--   psql -X -Atq -v ON_ERROR_STOP=1 -v home=production:ID -v first=production:ID -f removals_list.sql
-- "first" is the cluster production opened on (intevia/fly_database.py, FIRST_HOME).
SELECT public.removals_list(:'home', :'first');
