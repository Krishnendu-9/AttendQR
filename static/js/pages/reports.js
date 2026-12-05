// Reports (templates/reports.html): "View" on a session opens a dialog listing who attended it.
(function () {
  'use strict';

  const dialog = document.getElementById('attendanceModal');
  if (!dialog) return;
  const list = document.getElementById('attendanceList');
  const loading = document.getElementById('attendanceLoading');

  function set(id, value) { document.getElementById(id).textContent = value; }

  function viewAttendance(sessionId) {
    list.replaceChildren();
    loading.hidden = false;
    ['modalDept', 'modalSem', 'modalTeacher', 'modalDate'].forEach(function (id) { set(id, ''); });
    set('modalSubject', 'Loading...');
    set('modalTotal', '0');
    dialog.showModal();
    AttendQR.getJSON(AttendQR.url('sessionAttendance', sessionId))
      .then(function (data) {
        set('modalSubject', data.session.subject);
        set('modalDept', data.session.department);
        set('modalSem', data.session.semester);
        set('modalTeacher', data.session.teacher);
        set('modalDate', data.session.created_at);
        set('modalTotal', data.total);
        loading.hidden = true;
        if (!data.attendances.length) {
          list.appendChild(document.getElementById('attendanceEmpty').content.cloneNode(true));
          return;
        }
        data.attendances.forEach(function (att) {
          const row = document.getElementById('attendanceRow').content.cloneNode(true);
          row.querySelector('[data-name]').textContent = att.student_name;
          row.querySelector('[data-roll]').textContent = att.student_roll;
          row.querySelector('[data-email]').textContent = att.student_email;
          row.querySelector('[data-time]').textContent = att.timestamp;
          const how = row.querySelector('[data-how]');
          const manual = att.source === 'manual';
          how.classList.add(manual ? 'badge-info' : 'badge-outline');
          how.textContent = manual ? 'Marked by staff' : 'QR scan';
          if (manual) how.title = (att.marked_by ? att.marked_by + ': ' : '') + (att.note || '');
          list.appendChild(row);
        });
      })
      .catch(function () {
        dialog.close();
        AttendQRUI.toast('Could not load who attended this session. Try again.', 'danger');
      });
  }

  document.querySelectorAll('.view-attendance').forEach(function (button) {
    button.addEventListener('click', function () { viewAttendance(button.dataset.sessionId); });
  });
})();
