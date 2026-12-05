// Report filters (templates/components/report_filters.html): the semester and subject lists follow
// the department, and the dates are checked with messages of our own before the form is sent.
(function () {
  'use strict';

  const form = document.querySelector('form[data-report-filters]');
  if (!form) return;
  const deptSelect = document.getElementById('dept_select');
  const semSelect = document.getElementById('sem_select');
  const subjectSelect = document.getElementById('subject_select');
  deptSelect.addEventListener('change', function () {
    AttendQR.loadSemesters(semSelect, deptSelect.value);
    AttendQR.fillSelect(subjectSelect, [], { placeholder: 'All subjects' });
  });
  semSelect.addEventListener('change', function () {
    AttendQR.loadSubjects(subjectSelect, semSelect.value, { placeholder: 'All subjects' });
  });

  const today = form.dataset.today;  // YYYY-MM-DD in the institution's time zone
  const fromInput = document.getElementById('date_from');
  const toInput = document.getElementById('date_to');

  function setError(input, message) {
    document.getElementById(input.id + '_err').textContent = message;
    if (message) input.setAttribute('aria-invalid', 'true');
    else input.removeAttribute('aria-invalid');
  }

  function validateDates() {
    let fromError = '';
    let toError = '';
    if (fromInput.value && fromInput.value > today) fromError = 'From date cannot be in the future.';
    if (toInput.value && toInput.value > today) toError = 'To date cannot be in the future.';
    if (!fromError && fromInput.value && toInput.value && fromInput.value > toInput.value) fromError = 'From date cannot be later than To date.';
    setError(fromInput, fromError);
    setError(toInput, toError);
    return !fromError && !toError;
  }

  fromInput.addEventListener('change', function () {
    validateDates();
    if (toInput.value && toInput.value < fromInput.value) toInput.value = fromInput.value;
  });
  toInput.addEventListener('change', validateDates);
  form.addEventListener('submit', function (event) {
    // Department and semester are required; the browser's own check is off so dates get our messages.
    if (!form.checkValidity()) {
      event.preventDefault();
      form.reportValidity();
      return;
    }
    if (!validateDates()) event.preventDefault();
  });
})();
