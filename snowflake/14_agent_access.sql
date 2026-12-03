-- snowflake/14_agent_access.sql
-- CLO-85 · Let one person use the read-only AGENT role (the Streamlit app and the MCP server), and
-- check that AGENT can only read MART. Run by a Snowflake admin, once per person:
--   snow sql -c <admin_connection_name> -f snowflake/14_agent_access.sql -D "AGENT_USER=<NAME>"
-- Without -D the CLI stops with "SQL rendering error" before running anything. User names are not
-- written in this file (same rule as 00_setup.sql); they come in with -D.
--
-- Creates no role and grants AGENT nothing new. AGENT and its privileges come from 00_setup.sql
-- section 2 (CLO-28): USAGE on TEAM6_WH, INSIDERS and INSIDERS.MART, SELECT on MART's tables and
-- views (future grants, so new MART tables and MART.SIGNAL_EVENT_V are covered). On 11/30 AGENT was
-- granted only to SYSADMIN, so no user could switch to it unless they had SYSADMIN or ACCOUNTADMIN.
--
-- Secondary roles: a user's DEFAULT_SECONDARY_ROLES is ('ALL') unless changed, and then a session
-- whose role is AGENT still has the privileges of the user's other roles (TRANSFORMER, ...). Checked
-- on 11/30: in a session with role AGENT, STAGING.FILING was readable with secondary roles ALL and not
-- after USE SECONDARY ROLES NONE. mcp/server.py turns secondary roles off and refuses to run otherwise.
-- This file does not change DEFAULT_SECONDARY_ROLES, because the same users run the pipeline with
-- TRANSFORMER.

USE ROLE SECURITYADMIN;   -- grants roles to users; ACCOUNTADMIN also works


-- =====================================================================
-- 1. The person may switch to AGENT.
-- =====================================================================
GRANT ROLE AGENT TO USER <% AGENT_USER %>;


-- =====================================================================
-- 2. Checks.
-- =====================================================================
-- 2a. AGENT can only use the warehouse, the database and MART, and only SELECT from MART.
--     Expect 0 rows. A row here (another schema, a write privilege, an inherited role) is a problem.
SHOW GRANTS TO ROLE AGENT;
SELECT "privilege", "granted_on", "name"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))
WHERE NOT ("privilege" = 'USAGE' AND "granted_on" IN ('WAREHOUSE', 'DATABASE'))
  AND NOT ("privilege" = 'USAGE' AND "granted_on" = 'SCHEMA' AND "name" = 'INSIDERS.MART')
  AND NOT ("privilege" = 'SELECT' AND "granted_on" IN ('TABLE', 'VIEW') AND "name" LIKE 'INSIDERS.MART.%');

-- 2b. Future grants in MART give AGENT SELECT on new tables and views. Expect 2 rows (TABLE, VIEW).
SHOW FUTURE GRANTS IN SCHEMA INSIDERS.MART;
SELECT "privilege", "grant_on", "grantee_name"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))
WHERE "grantee_name" = 'AGENT';

-- 2c. The person now has AGENT. Expect a row with role AGENT.
SHOW GRANTS TO USER <% AGENT_USER %>;
