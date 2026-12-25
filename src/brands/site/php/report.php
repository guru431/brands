<?php
// «Кто владеет»: приём сообщений «Ошибка в этом звене?» (спецификация 2б, раздел 7.2).
// Без персональных данных: в файл жалобы не пишутся ни IP, ни User-Agent, ни Referer; IP — только хеш с секретной
// солью и только для лимита частоты (сутки). Файлы забирает конвейер на debian (шаг reports, rsync).
declare(strict_types=1);

const KV_WHAT = ['owner', 'share', 'ended', 'renamed', 'other'];
const KV_PER_IP = 5;
const KV_PER_DAY = 200;
const KV_MAX_NOTE = 1000;

function kv_build(string $ids, string $edge): ?int
{
    $list = @file($ids, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES);
    if ($list === false || !in_array($edge, $list, true)) {
        return null;
    }
    return preg_match('/^build=([1-9][0-9]*)$/', $list[0], $match) ? (int)$match[1] : 0;
}

function kv_count(string $file): ?int
{
    if (!file_exists($file)) {
        return 0;
    }
    $value = is_file($file) ? @file_get_contents($file) : false;
    if ($value === '') {  // прежний обработчик мог создать пустой суточный файл до записи первой жалобы
        return 0;
    }
    return $value !== false && preg_match('/\A[0-9]+\z/', $value) ? (int)$value : null;
}

function kv_rename(string $tmp, string $file): bool
{
    // На Windows краткая блокировка файла читателем даёт WinError 5 даже под суточным flock.
    // Повторяем только замену готового файла, не увеличивая счётчики второй раз.
    $attempts = PHP_OS_FAMILY === 'Windows' ? 5 : 1;
    for ($attempt = 0; $attempt < $attempts; $attempt++) {
        if ($attempt > 0) {
            usleep(20000);
        }
        if (@rename($tmp, $file)) {
            return true;
        }
    }
    return false;
}

function kv_private_write(string $tmp, string $value): bool
{
    $mask = umask(0077);
    try {
        return @file_put_contents($tmp, $value) === strlen($value) && @chmod($tmp, 0660);
    } finally {
        umask($mask);
    }
}

function kv_write_count(string $file, int $count): bool
{
    $tmp = dirname($file) . '/.count-' . bin2hex(random_bytes(8));
    $value = (string)$count;
    if (kv_private_write($tmp, $value) && kv_rename($tmp, $file)) {
        return true;
    }
    @unlink($tmp);
    return false;
}

// Соль создаётся один раз: под временным именем, потом link — он не перезаписывает, и файл появляется уже с
// содержимым. Одновременные первые запросы не пишут две соли (счётчик адреса не раздваивается) и не читают пустую
// (тогда в имени счётчика был бы хеш адреса без соли — по нему адрес восстанавливается перебором).
function kv_salt(string $reports): string
{
    $file = $reports . '/.salt';
    if (!is_file($file)) {
        $tmp = $reports . '/.salt-' . bin2hex(random_bytes(8));
        // Секрет закрыт уже при создании временного файла, независимо от umask PHP/Apache.
        $mask = umask(0077);
        try {
            $written = file_put_contents($tmp, bin2hex(random_bytes(32)));
        } finally {
            umask($mask);
        }
        if ($written !== false && @chmod($tmp, 0640)) {
            if ((!function_exists('link') || !@link($tmp, $file)) && !is_file($file)) {
                // Готового файла нет — это сбой файловой системы, а не гонка первых запросов.
                error_log('[report] salt creation failed: hard link unavailable');
            }
        }
        @unlink($tmp);
    }
    return trim((string)@file_get_contents($file));
}

/** @return array{0:int,1:string} код ответа и текст (или адрес перехода при 303) */
function kv_handle(array $server, array $post, string $reports, string $ids, int $now): array
{
    if (($server['REQUEST_METHOD'] ?? '') !== 'POST') {
        return [405, 'Принимается только отправка формы.'];
    }
    foreach (['website', 'e', 'what', 'note', 'build'] as $field) {
        if (array_key_exists($field, $post) && !is_string($post[$field])) {
            return [400, 'Неверный формат поля.'];
        }
    }
    $origin = $server['HTTP_ORIGIN'] ?? '';
    $host = strtolower($server['HTTP_HOST'] ?? '');
    if (($server['HTTP_SEC_FETCH_SITE'] ?? '') === 'cross-site'
        || ($origin !== '' && !in_array(strtolower($origin), ["https://$host", "http://$host"], true))) {
        return [403, 'Отправьте форму со страницы сайта.'];
    }
    if (($post['website'] ?? '') !== '') {
        return [400, 'Сообщение не принято.'];
    }
    $edge = (string)($post['e'] ?? '');
    $build = preg_match('/^[0-9a-f]{16}$/', $edge) ? kv_build($ids, $edge) : null;
    if ($build === null) {
        return [400, 'Звено не найдено — обновите страницу и попробуйте ещё раз.'];
    }
    if (isset($post['build'])) {
        $shown = filter_var($post['build'], FILTER_VALIDATE_INT, ['options' => ['min_range' => 1]]);
        if ($shown === false || $build > 0 && $shown > $build) {
            return [400, 'Номер сборки не найден — обновите страницу и попробуйте ещё раз.'];
        }
        $build = $shown;
    }
    $what = (string)($post['what'] ?? '');
    if (!in_array($what, KV_WHAT, true)) {
        return [400, 'Выберите, что не так.'];
    }
    $note = str_replace("\r\n", "\n", (string)($post['note'] ?? ''));
    $note = preg_replace('/[\x00-\x09\x0B-\x1F\x7F]/u', '', $note);
    if ($note === null) {  // с /u на не-UTF-8 preg_replace отдаёт null — иначе ушла бы жалоба с пустым пояснением
        return [400, 'Пояснение не в UTF-8 — отправьте форму со страницы сайта.'];
    }
    $length = preg_match_all('/./su', $note);
    if ($length === false || $length > KV_MAX_NOTE) {
        return [400, 'Пояснение длиннее ' . KV_MAX_NOTE . ' знаков.'];
    }
    // Жалобы — в подкаталоге new/: шаг reports забирает их оттуда (из корня rrsync — отказ, см. steps/reports.py)
    $inbox = $reports . '/new';
    if (!is_dir($reports) || !is_writable($reports) || !is_dir($inbox) || !is_writable($inbox)) {
        return [503, 'Приём сообщений временно недоступен.'];
    }
    $rate = $reports . '/.rate';
    if (!is_dir($rate)) {
        @mkdir($rate, 0770);
    }
    foreach (glob($rate . '/*') ?: [] as $old) {
        $modified = @filemtime($old);
        if ($modified !== false && $modified < $now - 2 * 86400) {
            @unlink($old);
        }
    }
    $salt = kv_salt($reports);
    if ($salt === '') {
        return [503, 'Приём сообщений временно недоступен.'];
    }
    $day = gmdate('Ymd', $now);
    $totalFile = $rate . '/' . $day . '-all';
    $ip = $server['REMOTE_ADDR'] ?? '';
    $packed = @inet_pton($ip);
    if ($packed !== false && strlen($packed) === 16) {
        $ip = substr($packed, 0, 8) . str_repeat("\0", 8);
    }
    $ipFile = $rate . '/' . $day . '-' . hash('sha256', $salt . $ip);
    // У дня отдельный файл блокировки: оба счётчика заменяются целиком, не меняя inode блокировки.
    $lock = @fopen($rate . '/' . $day . '.lock', 'c+');
    if ($lock === false) {
        return [503, 'Приём сообщений временно недоступен.'];
    }
    try {
        if (!flock($lock, LOCK_EX)) {
            return [503, 'Приём сообщений временно недоступен.'];
        }
        $total = kv_count($totalFile);
        $perIp = kv_count($ipFile);
        if ($total === null || $perIp === null) {
            return [503, 'Приём сообщений временно недоступен.'];
        }
        if ($perIp >= KV_PER_IP || $total >= KV_PER_DAY) {
            return [429, 'Слишком много сообщений за сутки — попробуйте завтра.'];
        }
        $name = gmdate('Ymd\THis', $now) . '-' . bin2hex(random_bytes(4)) . '.json';
        $report = ['edge' => $edge, 'what' => $what, 'note' => $note, 'received_at' => gmdate('Y-m-d\TH:i:s\Z', $now)];
        if ($build > 0) {
            $report['build'] = $build;
        }
        $body = json_encode($report, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        $tmp = $inbox . '/.tmp-' . $name;  // точка в начале: rsync --exclude='.*' недописанный файл не заберёт
        // Готовая жалоба становится видна rsync после успешной записи обоих счётчиков.
        if ($body === false || !kv_private_write($tmp, $body)
            || !kv_write_count($ipFile, $perIp + 1) || !kv_write_count($totalFile, $total + 1)
            || !kv_rename($tmp, $inbox . '/' . $name)) {
            @unlink($tmp);
            return [503, 'Приём сообщений временно недоступен.'];
        }
        return [303, '/report/thanks/'];
    } finally {
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

if (!defined('KV_TEST')) {
    $reports = getenv('KTOVLADEET_REPORTS_DIR') ?: dirname(__DIR__) . '/reports';
    $ids = getenv('KTOVLADEET_IDS_FILE') ?: __DIR__ . '/report/ids.txt';
    [$code, $text] = kv_handle($_SERVER, $_POST, $reports, $ids, time());
    header('Cache-Control: no-store');
    header('X-Robots-Tag: noindex, nofollow');
    if ($code === 303) {
        header('Location: ' . $text, true, 303);
        exit;
    }
    http_response_code($code);
    header('Content-Type: text/html; charset=utf-8');
    echo '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="robots" content="noindex">',
         '<title>Сообщение об ошибке — Кто владеет</title></head><body><p>',
         htmlspecialchars($text, ENT_QUOTES, 'UTF-8'), '</p><p><a href="/">На главную</a></p></body></html>';
}
