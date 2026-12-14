// Почтовый HTTPS-шлюз для бота Копилка (Google Apps Script)
// Вставьте этот код в https://script.google.com/ -> Новый проект -> Развернуть -> Веб-приложение
// Запуск: от имени "Я" (ваш Google-аккаунт), доступ: "Все" (защищено полем SECRET).

var SECRET = "ЗАМЕНИТЕ_НА_ВАШ_СЕКРЕТ";

function _json(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet(e) {
  return _json({ ok: true, service: "kopilka-mailer" });
}

function doPost(e) {
  try {
    var raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    var data = JSON.parse(raw);
    if (SECRET && data.secret !== SECRET) {
      return _json({ ok: false, error: "unauthorized" });
    }
    var to = data.to || Session.getActiveUser().getEmail();
    var subject = data.subject || "Дайджест Копилки";
    var text = data.text || "";
    var opts = {};
    if (data.html) {
      opts.htmlBody = data.html;
    }
    if (data.attachments && data.attachments.length) {
      opts.attachments = data.attachments.map(function (a) {
        var bytes = Utilities.base64Decode(a.data_b64);
        return Utilities.newBlob(bytes, a.mime || "application/zip", a.filename || "archive.zip");
      });
    }
    GmailApp.sendEmail(to, subject, text, opts);
    return _json({ ok: true });
  } catch (err) {
    return _json({ ok: false, error: String(err) });
  }
}
