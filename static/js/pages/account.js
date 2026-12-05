// My account (templates/account.html): the new password's strength meter, which also checks the
// current password is filled in and differs from the new one.
(function () {
  'use strict';

  const currentPassword = document.getElementById('current_password');
  const newPassword = document.getElementById('new_password');
  if (!currentPassword || !newPassword) return;

  AttendQR.bindPasswordMeter({
    password: newPassword,
    confirm: 'confirm_password',
    submit: 'updatePasswordButton',
    bar: 'passwordStrengthBar',
    label: 'passwordStrengthLabel',
    hint: 'passwordStrengthHint',
    match: 'passwordMatchStatus',
    watch: [currentPassword],
    extraValid: function () { return !!currentPassword.value && currentPassword.value !== newPassword.value; },
    extraProblem: function () {
      if (!currentPassword.value) return 'Enter your current password above.';
      if (currentPassword.value === newPassword.value) return 'The new password must be different from your current password.';
      return '';
    }
  });
})();
