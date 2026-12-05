// Staff accounts (templates/accounts.html): the add and edit dialogs show only the fields the
// chosen role uses, and the subject list follows the department.
(function () {
  'use strict';

  // Show only the fields the chosen role uses; required follows visibility.
  function applyRole(form, role) {
    form.querySelectorAll('[data-role-field]').forEach(function (wrapper) {
      const shown = wrapper.getAttribute('data-role-field').split(' ').indexOf(role) !== -1;
      wrapper.hidden = !shown;
      wrapper.querySelectorAll('input, select').forEach(function (control) {
        // An HOD's teacher name is optional (only if they also teach).
        control.required = shown && (control.name === 'department_id' || (control.name === 'teacher_name' && role === 'teacher'));
      });
    });
  }

  // New account
  const createForm = document.getElementById('addAccountForm');
  if (createForm) {
    const role = createForm.elements.role;
    const department = createForm.elements.department_id;
    const subject = createForm.elements.subject_id;
    const loadCreateSubjects = function () {
      if (role.value !== 'teacher') AttendQR.fillSelect(subject, [], { placeholder: 'Assign later' });
      else if (!department.value) AttendQR.fillSelect(subject, [], { placeholder: 'Select department first' });
      else AttendQR.loadDepartmentSubjects(subject, department.value);
    };
    const onRole = function () {
      applyRole(createForm, role.value);
      loadCreateSubjects();
      createForm.elements.password.dispatchEvent(new Event('input'));  // refresh the meter after a reset
    };
    role.addEventListener('change', onRole);
    department.addEventListener('change', loadCreateSubjects);
    createForm.addEventListener('record:filled', onRole);
    onRole();
    AttendQR.bindPasswordMeter({
      password: 'password', confirm: 'confirm_password', submit: 'addAccountButton',
      bar: 'passwordStrengthBar', label: 'passwordStrengthLabel', hint: 'passwordStrengthHint', match: 'passwordMatchStatus'
    });
  }

  // Edit account
  const editForm = document.querySelector('#account-edit-dialog form');
  if (editForm) {
    const editDepartment = editForm.elements.department_id;
    const editSubject = editForm.elements.subject_id;
    editDepartment.addEventListener('change', function () {
      AttendQR.loadDepartmentSubjects(editSubject, editDepartment.value, { placeholder: 'No change' });
    });
    editForm.addEventListener('record:filled', function (event) {
      const values = event.detail;
      applyRole(editForm, values.role);
      if (values.role === 'teacher' && values.department_id) {
        AttendQR.loadDepartmentSubjects(editSubject, values.department_id, { placeholder: 'No change' });
      } else {
        AttendQR.fillSelect(editSubject, [], { placeholder: 'No change' });
      }
    });
  }
})();
