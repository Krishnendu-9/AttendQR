// Generate QR (templates/generate_qr.html): the form that starts a session, and a live session's
// rotating code and attendance list. The reason dialogs open through data-record-dialog (ui.js).
(function () {
  'use strict';

  // ── A live session ─────────────────────────────────────────
  /* The QR stage carries data-session-id and data-refresh-ms. The code is fetched again on that
   * interval; when the number present changes, the attendance section is refreshed too. */
  function watchLiveSession(stage) {
    const sessionId = stage.dataset.sessionId;
    const qrImg = document.getElementById('qrCodeImage');
    const scanUrlText = document.getElementById('scanUrlText');
    const ended = document.getElementById('qrEnded');
    const fullscreen = document.getElementById('qrFullscreen');
    let timer = null;

    function stop() {
      clearInterval(timer);
      qrImg.closest('div').remove();
      scanUrlText.remove();
      stage.querySelectorAll('.qr-hint').forEach(function (el) { el.remove(); });
      if (fullscreen) fullscreen.closest('div').remove();
      if (document.fullscreenElement) document.exitFullscreen();
      ended.hidden = false;
    }

    // Show the code large on a projector; Esc leaves full screen.
    if (fullscreen && stage.requestFullscreen) {
      fullscreen.addEventListener('click', function () { stage.requestFullscreen(); });
    } else if (fullscreen) {
      fullscreen.closest('div').remove();
    }

    function attendanceSection() {
      return document.getElementById('qr-attendance');
    }

    // Never replace the list under someone typing a reason or using a dialog.
    function staffIsEditing() {
      const active = document.activeElement;
      const editingForm = active && attendanceSection().contains(active) && active.matches('input, select, textarea');
      return Boolean(editingForm || document.querySelector('dialog[open]'));
    }

    let reloadingAttendance = false;

    // When the number present changes, fetch this page again and swap in its attendance section,
    // so new scans appear without a manual reload.
    function refreshAttendance(present) {
      if (reloadingAttendance || String(present) === attendanceSection().dataset.present || staffIsEditing()) return;
      reloadingAttendance = true;
      fetch(window.location.href, { credentials: 'same-origin', headers: { Accept: 'text/html' } })
        .then(function (response) { return response.ok ? response.text() : Promise.reject(response.status); })
        .then(function (html) {
          const fresh = new DOMParser().parseFromString(html, 'text/html').getElementById('qr-attendance');
          if (!fresh || staffIsEditing()) return;
          attendanceSection().replaceWith(document.importNode(fresh, true));
        })
        .catch(function () { /* try again on the next refresh */ })
        .then(function () { reloadingAttendance = false; });
    }

    function refreshQR() {
      AttendQR.getJSON(AttendQR.url('sessionQr', sessionId))
        .then(function (data) {
          qrImg.src = data.image;
          scanUrlText.textContent = data.scan_url;
          refreshAttendance(data.present);
        })
        .catch(function (err) {
          if (err.status === 410 || err.status === 403 || err.status === 404) stop();
        });
    }

    timer = setInterval(refreshQR, Number(stage.dataset.refreshMs));
  }

  // ── The form that starts a session ─────────────────────────
  function bindSessionForm(classMode) {
    const deptSelect = document.getElementById('dept_select');
    const semSelect = document.getElementById('sem_select');
    const subjectSelect = document.getElementById('sub_select');
    const teacherSelect = document.getElementById('teacher_select');
    const groupSelect = document.getElementById('group_select');
    const specialTitle = document.getElementById('special_title');
    let departmentTeachers = [];

    // A subject with an assigned teacher limits the choice to that teacher and its co-teachers.
    function syncTeacherToSubject() {
      const option = subjectSelect.options[subjectSelect.selectedIndex];
      const isSpecial = classMode.value === 'special';
      if (option && option.dataset.groupId && !isSpecial && groupSelect.querySelector('option[value="' + option.dataset.groupId + '"]')) {
        groupSelect.value = option.dataset.groupId;  // the subject's own group (an elective, one lab batch)
      }
      if (!teacherSelect) return;
      const assignedId = option ? option.dataset.teacherId : '';
      if (assignedId && !isSpecial) {
        const choices = [{ id: assignedId, name: option.dataset.teacherName }].concat(JSON.parse(option.dataset.coTeachers || '[]'));
        AttendQR.fillSelect(teacherSelect, choices, { selected: assignedId });
      } else {
        const current = teacherSelect.value;
        AttendQR.fillSelect(teacherSelect, departmentTeachers, { placeholder: 'Select teacher', selected: current });
      }
    }

    function loadDepartmentTeachers() {
      if (!teacherSelect) return Promise.resolve();
      return AttendQR.loadTeachers(teacherSelect, deptSelect.value).then(function (items) {
        departmentTeachers = items;
        syncTeacherToSubject();
      });
    }

    function toggleClassMode() {
      const isSpecial = classMode.value === 'special';
      document.getElementById('subjectField').hidden = isSpecial;
      document.getElementById('specialTitleField').hidden = !isSpecial;
      subjectSelect.required = !isSpecial;
      specialTitle.required = isSpecial;
      if (isSpecial) subjectSelect.value = '';
      if (teacherSelect) teacherSelect.required = !isSpecial;
      syncTeacherToSubject();
    }

    deptSelect.addEventListener('change', function () {
      AttendQR.loadSemesters(semSelect, deptSelect.value);
      AttendQR.fillSelect(subjectSelect, [], { placeholder: 'Select subject' });
      AttendQR.fillSelect(groupSelect, [], { placeholder: 'Whole class' });
      loadDepartmentTeachers();
    });
    semSelect.addEventListener('change', function () {
      Promise.all([AttendQR.loadSubjects(subjectSelect, semSelect.value), AttendQR.loadGroups(groupSelect, semSelect.value)])
        .then(syncTeacherToSubject);
    });
    subjectSelect.addEventListener('change', syncTeacherToSubject);
    classMode.addEventListener('change', toggleClassMode);
    toggleClassMode();
  }

  const stage = document.querySelector('#qrStage[data-session-id]');
  if (stage) watchLiveSession(stage);
  const classMode = document.getElementById('class_mode');
  if (classMode) bindSessionForm(classMode);
})();
