// Sign-in: password first; if the account has 2FA, the server answers 2FA_CODE_REQUIRED and we ask for the code.
const BASE = document.querySelector('meta[name="base-path"]')?.content || '';
const $ = (id) => document.getElementById(id);
let needCode = false;
$('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('err').textContent = '';
  $('go').disabled = true;
  try {
    const body = {username: $('u').value.trim(), password: $('p').value, code: needCode ? $('c').value.replace(/\s/g, '') : ''};
    const r = await fetch(BASE + '/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)});
    const data = await r.json().catch(() => ({}));
    if (r.ok) {
      const next = new URLSearchParams(location.search).get('next') || '';
      location.href = (next.startsWith('/') && !next.startsWith('//')) ? next : BASE + '/';
      return;
    }
    if (data.detail === '2FA_CODE_REQUIRED') {
      needCode = true;
      $('stepPw').hidden = true;
      $('stepCode').hidden = false;
      $('go').textContent = 'Verify';
      $('c').focus();
      return;
    }
    $('err').textContent = data.detail || 'Sign-in failed';
    if (needCode) { $('c').value = ''; $('c').focus(); }
  } catch {
    $('err').textContent = "Can't reach the server";
  } finally {
    $('go').disabled = false;
  }
});
