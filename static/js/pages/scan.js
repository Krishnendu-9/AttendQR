// The student's attendance page (templates/scan_qr.html): "Mark attendance" posts to the URL on the
// button and shows the server's answer.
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

  button.addEventListener('click', function () {
    busy(true);
    AttendQR.postJSON(button.dataset.url)
      .then(function (data) {
        show(data.message, data.success);
        if (data.success) button.remove();
        else busy(false);
      })
      .catch(function () {
        show('Could not reach the server. Check your connection and try again.', false);
        busy(false);
      });
  });
})();
