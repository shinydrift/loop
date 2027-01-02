-- GitHub becomes a plugin. Wherever somebody uses it, it is installed already.
insert into plugins (id, name, installed_by)
select gen_random_uuid(), 'github', 'loop'
where exists (select 1 from sign_ins where service = 'github')
   or exists (
       select 1 from custom_agents a join custom_agent_versions v on v.agent_id = a.id
       where a.removed_at is null and (
           v.watches <> '{}'
           or exists (select 1 from unnest(v.tools) as t where split_part(t, ':', 1) = 'github')
       )
   );

-- Elsewhere its connection is gone until an admin installs it. See Connections.bring_back_github.
update connections set removed_at = now()
where sign_in = 'github' and removed_at is null
  and not exists (select 1 from plugins where name = 'github' and removed_at is null);
