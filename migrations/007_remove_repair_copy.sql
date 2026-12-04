-- SCT v7: align public copy with the current service list (no device repairs).

UPDATE site_settings
SET setting_value = REPLACE(setting_value, 'tech repair and IT support', 'IT support and technology help'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE setting_key = 'hero_heading';

UPDATE site_settings
SET setting_value = REPLACE(setting_value, 'technology repair and IT support', 'technology support and IT services'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE setting_key = 'footer_note';

UPDATE website_pages
SET body = REPLACE(body, 'local technology repair and IT support business', 'local technology support and IT services business'),
    meta_description = REPLACE(meta_description, 'tech repair and IT support business', 'tech support and IT services business'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE slug = 'about';

UPDATE faqs
SET question = 'Do I need to back up my device before a service visit?',
    answer = REPLACE(answer, 'diagnostics and repairs can carry', 'diagnostics and service work can carry'),
    category = 'Service',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE question = 'Do I need to back up my device before a repair?';

UPDATE content_blocks
SET body = REPLACE(body, 'Get your device repaired or problem resolved.', 'Get the problem resolved.'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE block_key = 'process';

UPDATE website_pages
SET meta_description = REPLACE(meta_description, 'repairs and IT services', 'technology services'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE slug = 'service-terms';

INSERT INTO schema_version (version) VALUES (7);
