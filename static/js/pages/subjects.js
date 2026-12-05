// Subjects (templates/subjects.html): the add/edit dialog's lists follow the class. The groups follow
// the semester; for the Principal, who chooses the department, semesters and teachers follow it.
(function () {
  'use strict';

  const form = document.querySelector('#subject-dialog form');
  if (!form) return;
  const department = form.elements.department_id;
  const semester = form.elements.semester_id;
  const teacher = form.elements.teacher_id;
  const coTeachers = document.getElementById('subject_co_teachers');
  const group = document.getElementById('subject_group');
  const counts = document.getElementById('subject_counts');
  const principal = Boolean(department);  // only the Principal's dialog has a department choice
  const teacherOptions = { placeholder: 'Assign later' };

  function chooseCoTeachers(ids) {
    const wanted = (ids || []).map(String);
    Array.prototype.forEach.call(coTeachers.options, function (option) { option.selected = wanted.indexOf(option.value) !== -1; });
  }

  semester.addEventListener('change', function () { AttendQR.loadGroups(group, semester.value); });
  if (principal) {
    department.addEventListener('change', function () {
      AttendQR.loadSemesters(semester, department.value);
      AttendQR.loadTeachers(teacher, department.value, teacherOptions);
      AttendQR.loadTeachers(coTeachers, department.value, { placeholder: null });
      AttendQR.fillSelect(group, [], { placeholder: 'Whole class' });
    });
  }
  form.addEventListener('record:filled', function (event) {
    const values = event.detail;
    counts.checked = values.counts !== false;
    if (principal) {
      AttendQR.loadSemesters(semester, values.department_id || '', { selected: values.semester_id });
      AttendQR.loadTeachers(teacher, values.department_id || '', Object.assign({ selected: values.teacher_id }, teacherOptions));
      AttendQR.loadTeachers(coTeachers, values.department_id || '', { placeholder: null })
        .then(function () { chooseCoTeachers(values.co_teacher_ids); });
    } else {
      chooseCoTeachers(values.co_teacher_ids);
    }
    AttendQR.loadGroups(group, values.semester_id || '', { selected: values.group_id });
  });
})();
