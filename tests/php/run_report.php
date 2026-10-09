<?php
// Обвязка тестов report.php: вход — JSON {script, server, post, reports, ids, now} на stdin, выход — [код, текст].
// post_b64 — поля формы в base64: так передаются байты, которых нет в JSON (например, не UTF-8).
define('KV_TEST', true);
$in = json_decode(stream_get_contents(STDIN), true);
foreach ($in['post_b64'] ?? [] as $key => $value) {
    $in['post'][$key] = base64_decode($value);
}
require $in['script'];
echo json_encode(kv_handle($in['server'], $in['post'], $in['reports'], $in['ids'], $in['now']), JSON_UNESCAPED_UNICODE);
