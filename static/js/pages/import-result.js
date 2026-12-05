// New logins (templates/import_result.html): download the one-time passwords as a CSV file.
// The rows are in <script id="credentialData" type="application/json">; the file name is on the button.
(function () {
  'use strict';

  const button = document.getElementById('downloadCredentials');
  const data = document.getElementById('credentialData');
  if (!button || !data) return;
  const rows = JSON.parse(data.textContent);

  function csvCell(value) {
    let text = String(value == null ? '' : value);
    // Spreadsheet apps run cells that start with these as formulas.
    if (/^[=+\-@\t\r]/.test(text)) text = "'" + text;
    return '"' + text.replace(/"/g, '""') + '"';
  }

  button.addEventListener('click', function () {
    const lines = [['roll_no', 'name', 'email', 'temporary_password']].concat(
      rows.map(function (r) { return [r.roll_no || '', r.name, r.email, r.password]; })
    );
    const csv = lines.map(function (line) { return line.map(csvCell).join(','); }).join('\r\n');
    const link = document.createElement('a');
    // The byte order mark makes Excel read the file as UTF-8.
    link.href = URL.createObjectURL(new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8' }));
    link.download = button.dataset.filename || 'student_logins.csv';
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
  });
})();
