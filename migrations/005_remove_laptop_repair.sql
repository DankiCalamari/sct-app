-- SCT v5: remove the laptop-repair offering and remaining laptop wording.

DELETE FROM service_pages WHERE slug = 'laptop-repair';

UPDATE site_settings
SET setting_value = 'Computers, tablets, technical problems and everyday IT support — handled locally, explained clearly.',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE setting_key = 'hero_subheading';

UPDATE faqs
SET answer = 'We help with computers, tablets, and the home or business technology connected to them.',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE question = 'What kinds of devices do you work with?';

UPDATE website_pages
SET body = REPLACE(body, 'computers, laptops, tablets', 'computers, tablets'),
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE slug = 'about';

UPDATE service_pages
SET short_description = 'Diagnosis and repair for desktop computers.',
    overview = 'SCT diagnoses and repairs desktop computers for homes and small businesses across Mildura and Sunraysia.',
    faq = 'Do you repair desktop PCs? Yes — desktop computers are covered.',
    updated_at = '2026-11-18T00:00:00+00:00'
WHERE slug = 'computer-repair';

INSERT INTO schema_version (version) VALUES (5);
