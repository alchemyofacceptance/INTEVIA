-- INTEVIA: the logins, their ownership and rights, on an empty PostgreSQL 17.
--
-- Run once, as the server's administrator, in psql, connected to the database "postgres":
--     psql -X -v ON_ERROR_STOP=1 -f ops/restore/logins.sql
-- It makes what production has (C1_VC staging, OPS/FLY_TRIAL, T2 steps 4 and 5 of 15 December 2026):
-- three roles that cannot sign in, two logins that can, and the empty database "intevia".
-- It sets no password. A login made here cannot sign in until its password is typed with \password.
-- It is not for Fly Managed Postgres, where Fly makes the three roles itself and no login may make a role:
-- there, the two logins are made with Fly's own command, and this file's last part alone is typed by hand.
--
-- Nothing here is a table right. The website's rights come from its role, as on production.

\set ON_ERROR_STOP 1

-- 1. The three roles. schema_admin owns everything a migration makes. writer and reader carry the rights.
CREATE ROLE schema_admin NOLOGIN;
CREATE ROLE writer NOLOGIN;
CREATE ROLE reader NOLOGIN;
GRANT pg_read_all_data TO schema_admin, writer, reader;
GRANT pg_write_all_data TO schema_admin, writer;

-- 2. The two logins. The website writes and owns nothing. The backup reads and owns nothing.
CREATE ROLE intevia_web LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS IN ROLE writer;
CREATE ROLE intevia_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS IN ROLE reader;

-- 3. The empty database: UTF-8, production's locale, nothing copied from a template that was changed.
CREATE DATABASE intevia TEMPLATE template0 ENCODING 'UTF8' LOCALE_PROVIDER libc LOCALE 'en_US.utf8';
REVOKE ALL ON DATABASE intevia FROM PUBLIC;
GRANT CONNECT, TEMPORARY, CREATE ON DATABASE intevia TO schema_admin;
GRANT CONNECT ON DATABASE intevia TO writer, reader;

-- 4. Schema public, as production has it: its owner unchanged, everyone may use it, schema_admin may create in it.
\connect intevia
GRANT USAGE, CREATE ON SCHEMA public TO schema_admin;

-- 5. What was made, for the record.
SELECT r.rolname, r.rolcanlogin, r.rolsuper,
       ARRAY(SELECT g.rolname::text FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.roleid WHERE m.member=r.oid ORDER BY 1) AS member_of
FROM pg_roles r WHERE r.rolname IN ('schema_admin','writer','reader','intevia_web','intevia_backup') ORDER BY 1;
SELECT n.nspname, pg_get_userbyid(n.nspowner) AS owner, n.nspacl FROM pg_namespace n WHERE n.nspname='public';
