/* profile.html: show the anniversary field only for married devotees, and preview a newly chosen photo. */
(function () {
    var married = document.getElementById('id_is_married');
    var row = document.getElementById('anniversary-row');
    if (married && row) {
        var sync = function () { row.hidden = !married.checked; };
        married.addEventListener('change', sync);
        sync();
    }

    var input = document.getElementById('id_photo');
    var preview = document.getElementById('photo-preview');
    var initial = document.getElementById('photo-initial');
    if (input && preview) {
        input.addEventListener('change', function () {
            var file = input.files && input.files[0];
            if (!file || !window.FileReader) { return; }
            var reader = new FileReader();
            reader.onload = function (event) {
                preview.src = event.target.result;
                preview.hidden = false;
                if (initial) { initial.hidden = true; }
            };
            reader.readAsDataURL(file);
        });
    }
})();
