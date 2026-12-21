<?php
// Один запрос JSON на строку stdin, в ответ — строка [код, текст]. Отдельный процесс может завершить ввод EOF.
// post_b64 — поля формы в base64: так передаются байты, которых нет в JSON (например, не UTF-8).
define('KV_TEST', true);
require __DIR__ . '/../../src/brands/site/php/report.php';
while (($line = fgets(STDIN)) !== false) {
    clearstatcache(true);
    $in = json_decode($line, true, 512, JSON_THROW_ON_ERROR);
    foreach ($in['post_b64'] ?? [] as $key => $value) {
        $in['post'][$key] = base64_decode($value);
    }
    $reply = kv_handle($in['server'], $in['post'], $in['reports'], $in['ids'], $in['now']);
    echo json_encode($reply, JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR), "\n";
}
