/* Runs unseen inside Premiere Pro and does what the Reel Recreate app asks for.
   The two talk through small files in .reel-recreate in the user's home folder: alive.json, request.json and reply.json.
   Nothing is written in this folder, so Adobe's signature check keeps passing. */
(function () {
  var VERSION = 3;
  var fs = require('fs'), path = require('path'), url = require('url');
  var folder = path.dirname(url.fileURLToPath(location.href.split(/[?#]/)[0]));
  var post = path.join(require('os').homedir(), '.reel-recreate');
  var file = path.join(post, 'request.json'), script = path.join(folder, 'import.jsx').replace(/\\/g, '/');
  var self = path.join(folder, 'connect.js'), born = fs.statSync(self).mtimeMs, busy = false;

  function write(name, data) {
    var to = path.join(post, name);
    fs.writeFileSync(to + '.part', JSON.stringify(data));
    fs.renameSync(to + '.part', to);
  }

  function check() {
    try {
      if (!busy && fs.statSync(self).mtimeMs !== born) return location.reload();  // The app was updated.
      write('alive.json', {time: Date.now(), version: VERSION});
      if (busy || !fs.existsSync(file)) return;
      var request = JSON.parse(fs.readFileSync(file, 'utf8'));
      if (Date.now() - request.time > 600000) return fs.unlinkSync(file);
      busy = true;
      window.__adobe_cep__.evalScript('$.evalFile(' + JSON.stringify(script) + ');reelRecreateRun(' + JSON.stringify(request) + ')', function (answer) {
        busy = false;
        if (answer === 'wait') return;  // No project is open yet.
        try { fs.unlinkSync(file); } catch (e) {}
        write('reply.json', {id: request.id, answer: String(answer)});
      });
    } catch (e) {}
  }
  if (!fs.existsSync(post)) fs.mkdirSync(post);
  setInterval(check, 1000);
  check();
})();
