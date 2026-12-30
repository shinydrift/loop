-- Pages save each change by itself. All that one person changes before they leave the page has the
-- same visit here, and counts as one version for people. A run still names the row that it had.
alter table custom_agent_versions add column visit uuid;
