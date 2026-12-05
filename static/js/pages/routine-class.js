// A class's routine while editing a draft (templates/routine_class.html): the add/edit class dialog
// picks times from the bell schedule's periods, and fills the teachers and the delete button.
// The periods of each weekday are in <script id="routine-periods" type="application/json">.
(function () {
  'use strict';

  const data = document.getElementById('routine-periods');
  const form = document.querySelector('#entry-dialog form');
  if (!data || !form) return;
  const periods = JSON.parse(data.textContent);
  const weekday = form.elements.weekday;
  const start = form.elements.start_time;
  const end = form.elements.end_time;
  const period = document.getElementById('entry_period');
  const length = document.getElementById('entry_length');
  const teachers = document.getElementById('entry_teachers');
  const remove = form.querySelector('[data-entry-delete]');

  function classPeriods() {
    return (periods[weekday.value] || []).filter(function (p) { return !p['break']; });
  }
  function fillPeriods(selectedStart) {
    const list = classPeriods();
    AttendQR.fillSelect(period, list.map(function (p, i) {
      return { id: i, name: p.label + ' · ' + p.start };
    }), { placeholder: 'Custom time' });
    const match = list.findIndex(function (p) { return p.start === selectedStart; });
    period.value = match === -1 ? '' : String(match);
    length.value = '1';
  }
  function applyPeriod() {
    const list = classPeriods();
    if (period.value === '') return;
    const first = Number(period.value);
    const last = Math.min(first + Number(length.value || 1) - 1, list.length - 1);
    start.value = list[first].start;
    end.value = list[last].end;
  }
  weekday.addEventListener('change', function () { fillPeriods(start.value); });
  period.addEventListener('change', applyPeriod);
  length.addEventListener('change', applyPeriod);
  form.addEventListener('record:filled', function (event) {
    const values = event.detail;
    const chosen = (values.teacher_ids || []).map(String);
    Array.prototype.forEach.call(teachers.options, function (option) { option.selected = chosen.indexOf(option.value) !== -1; });
    fillPeriods(values.start_time || '');
    if (values.start_time && values.end_time && period.value !== '') {
      // Show the length that matches a saved multi-period class.
      const list = classPeriods();
      const count = list.slice(Number(period.value)).findIndex(function (p) { return p.end === values.end_time; });
      if (count >= 0 && count < 4) length.value = String(count + 1);
    }
    remove.formAction = values.delete_url || '';
  });
})();
