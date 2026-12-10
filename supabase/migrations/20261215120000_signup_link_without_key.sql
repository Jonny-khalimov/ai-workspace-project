-- Feature 1 follow-up: the employee key never appears in a URL.
--
-- The old invite link (/invite/<key>) put the key in the address bar, where it ends up in browser
-- history, server/proxy logs and Referer headers. The admin now shares a plain link
-- (/signup?type=employee) and gives the company name and the key separately; the worker types
-- them in. Nothing looks a key up any more just to pre-fill the company name, so the lookup
-- function goes (fewer public ways to test whether a key exists).
--
-- worker_key_check() (POST /worker-keys/check, key in the body) and the sign-up trigger are unchanged.

drop function if exists public.worker_key_preview(text);
