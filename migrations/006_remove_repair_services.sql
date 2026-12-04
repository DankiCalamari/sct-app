-- SCT v6: remove computer-repair and tablet-repair offerings.

DELETE FROM service_pages WHERE slug IN ('computer-repair', 'tablet-repair');

UPDATE site_settings
SET setting_value = 'Technical problems, networks and everyday IT support — handled locally, explained clearly.',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE setting_key = 'hero_subheading';

UPDATE faqs
SET answer = 'We help with the home and business technology you rely on, including networks, devices and everyday IT problems.',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE question = 'What kinds of devices do you work with?';

UPDATE website_pages
SET body = REPLACE(body, 'computers, tablets, networks and everyday IT problems', 'networks, devices and everyday IT problems'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE slug = 'about';

INSERT INTO schema_version (version) VALUES (6);
