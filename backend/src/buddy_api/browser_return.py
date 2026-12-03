"""A completed browser document with encrypted HTTPS and legacy native returns."""

import base64
import hashlib

from fastapi import APIRouter
from starlette.responses import HTMLResponse

from buddy_identity.config import BROWSER_CALLBACK_PATH, BROWSER_SIGNOUT_PATH

# No request values are interpolated into HTML or JavaScript. OAuth parameters are
# read in the browser only and removed from history immediately. New clients send
# only an encrypted return to the same origin; old clients retain native delivery.
SCRIPT = r"""(() => {
  const search = window.location.search;
  const fragment = window.location.hash;
  const signedOut = window.location.pathname.endsWith('/signed-out');
  window.history.replaceState(null, '', window.location.pathname);
  const title = document.getElementById('title');
  const message = document.getElementById('message');
  const invalid = () => {
    title.textContent = 'Start sign-in from Buddy';
    message.textContent = 'This browser return is missing or expired. Open Buddy and try again.';
  };
  if (fragment || search.length > 8192) { invalid(); return; }
  const params = new URLSearchParams(search);
  let target;
  if (signedOut) {
    if (Array.from(params).length) { invalid(); return; }
    target = 'org.buddy.desktop://oauth/signed-out';
    title.textContent = 'Return to Buddy';
    message.textContent = 'Browser sign-out is complete. Return to Buddy and close this tab.';
  } else {
    const allowed = new Set(['state', 'code', 'error', 'error_description']);
    const bad = Array.from(params.keys()).some(key =>
      !allowed.has(key) || params.getAll(key).length !== 1);
    if (bad) {
      invalid(); return;
    }
    const state = params.get('state');
    const code = params.get('code');
    const error = params.get('error');
    const safe = (value, limit) => value && value.length <= limit &&
      !/[\u0000-\u0020\u007f]/.test(value);
    if (!safe(state, 256) || params.has('code') === params.has('error') ||
        (params.has('code') && !safe(code, 4096)) ||
        (params.has('error') && !safe(error, 128))) { invalid(); return; }
    if (state.startsWith('buddy-v1-')) {
      const post = async (action, body) => {
        const response = await fetch('/auth/desktop/handoff/v1/' + action, {
          method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
          signal: AbortSignal.timeout(15000)
        });
        if (!response.ok) throw new Error('Handoff unavailable');
        return response.json();
      };
      const encode = bytes => btoa(String.fromCharCode(...new Uint8Array(bytes)));
      const decode = value => Uint8Array.from(atob(value), c => c.charCodeAt(0));
      title.textContent = 'Finishing sign-in';
      message.textContent = 'Sending the browser result securely to Buddy…';
      const deliver = async () => {
        try {
          const registration = await post('key', {state});
          const publicKey = await crypto.subtle.importKey('spki', decode(registration.public_key),
            {name: 'RSA-OAEP', hash: 'SHA-256'}, false, ['encrypt']);
          const key = await crypto.subtle.generateKey(
            {name: 'AES-GCM', length: 256}, true, ['encrypt']);
          const nonce = crypto.getRandomValues(new Uint8Array(12));
          const plaintext = new TextEncoder().encode(
            JSON.stringify({state, ...(code ? {code} : {error})}));
          const data = await crypto.subtle.encrypt(
            {name: 'AES-GCM', iv: nonce, additionalData: new TextEncoder().encode(state)},
            key, plaintext);
          const wrapped = await crypto.subtle.encrypt({name: 'RSA-OAEP'}, publicKey,
            await crypto.subtle.exportKey('raw', key));
          await post('complete', {state, sealed: {
            key: encode(wrapped), nonce: encode(nonce), data: encode(data)}});
          title.textContent = error ? 'Sign-in was not completed' : 'Return to Buddy';
          message.textContent = error
            ? 'Continue in Buddy to retry or cancel. You can close this tab.'
            : 'The browser result was sent. Return to Buddy and close this tab. ' +
              'Buddy will finish checking your account.';
        } catch {
          title.textContent = 'Could not return to Buddy';
          message.textContent = 'Return to Buddy, cancel this sign-in, and try again. ' +
            'This sign-in may have expired or the connection was interrupted.';
        }
      };
      window.addEventListener('load', deliver, {once: true});
      window.addEventListener('pageshow', event => { if (event.persisted) invalid(); });
      return;
    }
    const native = new URLSearchParams({state});
    native.set(code ? 'code' : 'error', code || error);
    target = 'org.buddy.desktop://oauth/callback?' + native.toString();
    if (target.length > 8192) { invalid(); return; }
    title.textContent = error ? 'Sign-in was not completed' : 'Return to Buddy';
    message.textContent = error
      ? 'Continue in Buddy to retry or cancel. You can close this tab.'
      : 'The browser step is complete. Return to Buddy and close this tab. ' +
        'Buddy will finish checking your account.';
  }
  // Commit a real HTTPS page before asking the browser to launch another app.
  // The finish page asks users to return to Buddy themselves.
  window.addEventListener('load', () => { window.location.assign(target); }, {once: true});
  window.addEventListener('pageshow', event => { if (event.persisted) invalid(); });
})();"""

# White, Buddy orange and black only, matching the desktop app and the hosted sign-in pages.
STYLE = """html {color-scheme: dark; background: #000000; color: #FFFFFF;
font: 17px/1.6 system-ui, sans-serif;} body {margin: 0; min-height: 100svh;
display: grid; place-items: center;} main {max-width: 34rem; margin: 2rem; padding: 2.5rem;
border: 1px solid rgba(245, 132, 61, .35); border-radius: 14px; background: #000000;}
.brand {color: #F5843D; font-weight: 700; letter-spacing: .12em; font-size: .8rem;}
h1 {font-size: 2rem; line-height: 1.2; letter-spacing: -.02em; margin: 1rem 0;}
p {color: #FFFFFF;}"""


def csp_hash(content: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(content.encode()).digest()).decode() + "'"


HTML = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    '<meta name="referrer" content="no-referrer"><title>Return to Buddy</title>'
    f"<style>{STYLE}</style></head><body><main>"
    '<div class="brand">BUDDY</div><h1 id="title">Return to Buddy</h1>'
    '<p id="message" role="status">Return to Buddy to complete your account check. '
    "You can close this tab.</p>"
    "<noscript><p>JavaScript is needed to return to the app. Enable it, then start sign-in "
    "again from Buddy.</p></noscript></main>"
    f"<script>{SCRIPT}</script></body></html>"
)


def browser_return_router() -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.api_route(BROWSER_CALLBACK_PATH, methods=["GET", "HEAD"])
    @router.api_route(BROWSER_SIGNOUT_PATH, methods=["GET", "HEAD"])
    async def browser_return() -> HTMLResponse:
        return HTMLResponse(
            HTML,
            headers={
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Cross-Origin-Opener-Policy": "same-origin",
                "Content-Security-Policy": (
                    f"default-src 'none'; connect-src 'self'; script-src {csp_hash(SCRIPT)}; "
                    f"style-src {csp_hash(STYLE)}; base-uri 'none'; form-action 'none'; "
                    "frame-ancestors 'none'"
                ),
            },
        )

    return router
