-- 已有账号只补充缺少的普通模板，用户同名模板及其引用原样保留。
BEGIN IMMEDIATE;
WITH templates (id, element_kind, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref,
     default_anchor_type, config_schema_json, render_key, device_type_id) AS (VALUES
    ('builtin.chair', 'item', '椅子', 'furniture', 55, 56, 86, 'chair',
     'data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2080%2060%22%3E%3Cpath%20d%3D%22M18%206h44v25H18zM19%2035v20m42-20v20%22%20stroke%3D%22%23805438%22%20stroke-width%3D%225%22%20fill%3D%22%23e5b879%22%2F%3E%3Crect%20x%3D%2212%22%20y%3D%2227%22%20width%3D%2256%22%20height%3D%2212%22%20rx%3D%224%22%20fill%3D%22%23be8954%22%2F%3E%3C%2Fsvg%3E',
     'floor', '{"properties":[{"key":"color","label":"颜色","type":"color","default":"#e9c291"}]}',
     'builtin.chair', NULL),
    ('builtin.tv', 'item', '电视', 'appliance', 126, 32, 82, 'tv',
     'data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2080%2060%22%3E%3Crect%20x%3D%224%22%20y%3D%225%22%20width%3D%2272%22%20height%3D%2239%22%20rx%3D%224%22%20fill%3D%22%23243640%22%2F%3E%3Cpath%20d%3D%22M9%2010h62v28H9z%22%20fill%3D%22%237798ac%22%2F%3E%3Cpath%20d%3D%22M31%2043l-5%209h28l-5-9%22%20stroke%3D%22%23334155%22%20stroke-width%3D%224%22%2F%3E%3C%2Fsvg%3E',
     'floor', '{"properties":[{"key":"color","label":"颜色","type":"color","default":"#c6b195"}]}',
     'builtin.tv', NULL),
    ('builtin.plant', 'item', '盆栽', 'furniture', 42, 42, 84, 'plant',
     'data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2080%2060%22%3E%3Cpath%20fill%3D%22%2363875d%22%20d%3D%22M40%2040Q-2%205%2017%209Q38%2010%2040%2033Q39-18%2057%2011Q60%2025%2043%2035Q78%200%2068%2024Q62%2036%2040%2040Z%22%2F%3E%3Cpath%20d%3D%22M20%2034h40l-7%2022H27z%22%20fill%3D%22%23b37753%22%2F%3E%3C%2Fsvg%3E',
     'floor', '{"properties":[{"key":"color","label":"颜色","type":"color","default":"#ddd5b9"}]}',
     'builtin.plant', NULL),
    ('builtin.coffee-table', 'item', '茶几', 'furniture', 92, 55, 42, 'coffee-table',
     'data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2080%2060%22%3E%3Cpath%20d%3D%22M14%2028v20m52-20v20M14%2041h52%22%20stroke%3D%22%236a4633%22%20stroke-width%3D%225%22%2F%3E%3Crect%20x%3D%225%22%20y%3D%2216%22%20width%3D%2270%22%20height%3D%2214%22%20rx%3D%224%22%20fill%3D%22%23c7905a%22%2F%3E%3C%2Fsvg%3E',
     'floor', '{"properties":[{"key":"color","label":"颜色","type":"color","default":"#bb8a62"}]}',
     'builtin.coffee-table', NULL),
    ('builtin.fridge', 'item', '冰箱', 'appliance', 74, 68, 182, 'fridge',
     'data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2080%2060%22%3E%3Crect%20x%3D%2220%22%20y%3D%222%22%20width%3D%2240%22%20height%3D%2256%22%20rx%3D%224%22%20fill%3D%22%23adc3cc%22%2F%3E%3Cpath%20d%3D%22M20%2038h40M29%2014v14%22%20stroke%3D%22%23436075%22%20stroke-width%3D%224%22%2F%3E%3C%2Fsvg%3E',
     'floor', '{"properties":[{"key":"color","label":"颜色","type":"color","default":"#d7dfdf"}]}',
     'builtin.fridge', NULL),
    ('builtin.toilet', 'item', '马桶', 'furniture', 40, 70, 75, 'toilet',
     'data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2080%2060%22%3E%3Crect%20x%3D%2220%22%20y%3D%222%22%20width%3D%2240%22%20height%3D%2217%22%20rx%3D%223%22%20fill%3D%22%2393a8b9%22%2F%3E%3Cellipse%20cx%3D%2240%22%20cy%3D%2235%22%20rx%3D%2221%22%20ry%3D%2222%22%20fill%3D%22%23e8eff6%22%20stroke%3D%22%2393a8b9%22%20stroke-width%3D%223%22%2F%3E%3Cellipse%20cx%3D%2240%22%20cy%3D%2235%22%20rx%3D%2212%22%20ry%3D%2214%22%20fill%3D%22%23bdd5df%22%2F%3E%3C%2Fsvg%3E',
     'floor', '{"properties":[{"key":"color","label":"颜色","type":"color","default":"#f1f4f5"}]}',
     'builtin.toilet', NULL)
)
INSERT INTO item_types
    (owner_id, id, element_kind, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref,
     default_anchor_type, config_schema_json, render_key, device_type_id)
SELECT owners.owner_id, templates.*
FROM (SELECT DISTINCT owner_id FROM item_types) AS owners
CROSS JOIN templates
WHERE 1
ON CONFLICT DO NOTHING;

PRAGMA user_version = 9;
COMMIT;
