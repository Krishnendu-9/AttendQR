// The student's attendance page (templates/scan_qr.html): "Mark attendance" posts to the URL on the
// button and shows the server's answer.
//
// With passkeys on (data-passkey-url, PASSKEYS=1) it first asks the server what this phone must do:
// register a passkey (navigator.credentials.create), sign this scan with its passkey
// (navigator.credentials.get), or nothing. A phone without WebAuthn posts without one, and the
// server decides whether that is enough (attendqr/services/passkeys.py).
(function () {
  'use strict';

  const button = document.getElementById('submitBtn');
  const output = document.getElementById('msg');
  if (!button || !output) return;

  function show(message, success) {
    const node = document.getElementById(success ? 'msg-success' : 'msg-error').content.cloneNode(true);
    node.querySelector('[data-msg]').textContent = message;
    output.replaceChildren(node);
  }

  function busy(on) {
    button.disabled = on;
    button.classList.toggle('is-busy', on);
  }

  // ── WebAuthn's binary fields travel as base64url text ──────
  function toBuffer(text) {
    const base64 = text.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((text.length + 3) % 4);
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
    return bytes.buffer;
  }

  function toText(buffer) {
    let binary = '';
    new Uint8Array(buffer).forEach(function (byte) { binary += String.fromCharCode(byte); });
    return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function withIds(list) {
    return (list || []).map(function (item) { return Object.assign({}, item, { id: toBuffer(item.id) }); });
  }

  function creationOptions(options) {
    return Object.assign({}, options, {
      challenge: toBuffer(options.challenge),
      user: Object.assign({}, options.user, { id: toBuffer(options.user.id) }),
      excludeCredentials: withIds(options.excludeCredentials)
    });
  }

  function requestOptions(options) {
    return Object.assign({}, options, {
      challenge: toBuffer(options.challenge),
      allowCredentials: withIds(options.allowCredentials)
    });
  }

  function credentialJSON(credential) {
    const response = credential.response;
    const json = {
      id: credential.id,
      rawId: toText(credential.rawId),
      type: credential.type,
      clientExtensionResults: credential.getClientExtensionResults ? credential.getClientExtensionResults() : {},
      response: { clientDataJSON: toText(response.clientDataJSON) }
    };
    if (response.attestationObject) {
      json.response.attestationObject = toText(response.attestationObject);
      if (response.getTransports) json.response.transports = response.getTransports();
    }
    if (response.authenticatorData) {
      json.response.authenticatorData = toText(response.authenticatorData);
      json.response.signature = toText(response.signature);
      if (response.userHandle) json.response.userHandle = toText(response.userHandle);
    }
    return json;
  }

  // What to send with the confirmation: {} or { passkey: ... }. Rejects with a message to show.
  function passkeyStep() {
    const url = button.dataset.passkeyUrl;
    if (!url || !window.PublicKeyCredential || !navigator.credentials) return Promise.resolve({});
    return AttendQR.getJSON(url)
      .catch(function () { return { mode: 'none' }; }) // the confirmation itself will say what is wrong
      .then(function (data) {
        if (data.mode === 'register') {
          return navigator.credentials.create({ publicKey: creationOptions(data.options) })
            .then(function (credential) {
              return AttendQR.postJSON(url, { credential: credentialJSON(credential) });
            })
            .then(function (result) {
              if (!result.success) throw new Error(result.message);
              return {};
            });
        }
        if (data.mode === 'confirm') {
          return navigator.credentials.get({ publicKey: requestOptions(data.options) })
            .then(function (credential) { return { passkey: credentialJSON(credential) }; });
        }
        return {};
      })
      .catch(function (error) {
        if (error && error.name === 'NotAllowedError') {
          throw new Error('The passkey prompt was closed. Tap Mark My Attendance and confirm with your fingerprint or screen lock.');
        }
        throw error;
      });
  }

  button.addEventListener('click', function () {
    busy(true);
    passkeyStep()
      .then(function (body) {
        return AttendQR.postJSON(button.dataset.url, body).then(function (data) {
          show(data.message, data.success);
          if (data.success) button.remove();
          else busy(false);
        }, function () {
          show('Could not reach the server. Check your connection and try again.', false);
          busy(false);
        });
      })
      .catch(function (error) {
        show((error && error.message) || 'The passkey could not be used on this phone.', false);
        busy(false);
      });
  });
})();
