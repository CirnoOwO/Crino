package org.cirno.journal;

import static org.cirno.journal.Members.*;
import java.io.*;
import java.net.*;
import java.nio.ByteBuffer;
import java.nio.channels.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import org.jsoup.Jsoup;
import org.springframework.beans.factory.DisposableBean;
import org.springframework.stereotype.Component;
import reactor.core.Disposable;
import reactor.core.scheduler.Schedulers;
import run.halo.app.extension.Metadata;
import run.halo.moments.Moment;

/** Local, one-entry-at-a-time publication channel. Not an HTTP or MCP publishing endpoint. */
@Component
public final class Journal implements DisposableBean {
    private static final String TAG = "琪露诺的日记";
    private static final ZoneId ZONE = ZoneId.of("Asia/Shanghai");
    private final Members members;
    private final Path dir;
    private final Path endpoint;
    private final Disposable worker;
    private volatile ServerSocketChannel listener;
    private volatile boolean stopped;

    public Journal(Members members) {
        this.members = members;
        dir = members.home.resolve("ipc");
        endpoint = dir.resolve("journal.sock");
        worker = Schedulers.boundedElastic().schedulePeriodically(this::step,0,250,TimeUnit.MILLISECONDS);
    }

    private synchronized void open() throws IOException {
        if (stopped || !Files.isDirectory(members.home,LinkOption.NOFOLLOW_LINKS)
            || !Files.isDirectory(dir,LinkOption.NOFOLLOW_LINKS)) return;
        if (Files.exists(endpoint,LinkOption.NOFOLLOW_LINKS)) {
            if (Files.isSymbolicLink(endpoint) || !Files.readAttributes(endpoint,
                    java.nio.file.attribute.BasicFileAttributes.class,LinkOption.NOFOLLOW_LINKS).isOther()) return;
            Files.delete(endpoint);
        }
        ServerSocketChannel server = ServerSocketChannel.open(StandardProtocolFamily.UNIX);
        try {
            server.configureBlocking(false);
            server.bind(UnixDomainSocketAddress.of(endpoint),4);
            if (dir.getFileSystem().supportedFileAttributeViews().contains("unix")) {
                Files.setAttribute(endpoint,"unix:gid",Files.getAttribute(dir,"unix:gid"));
                Files.setPosixFilePermissions(endpoint, PosixFilePermissions.fromString("rw-rw----"));
            }
            listener = server;
        } catch (Exception ex) {
            server.close();
            throw ex;
        }
    }

    private void step() {
        try {
            if (listener == null && !stopped) open();
            var l = listener;
            if (stopped || l == null) return;
            try (var peer = l.accept()) {
                if (peer == null) return;
                var timeout = Schedulers.parallel().schedule(() -> {
                    try { peer.close(); } catch (IOException ignored) {}
                }, 5, TimeUnit.SECONDS);
                try {
                    String response;
                    try {
                        byte[] buf = Channels.newInputStream(peer).readNBytes(8193);
                        need(buf.length > 0 && buf.length <= 8192,"invalid");
                        var root = JSON.readTree(buf);
                        need(root.isObject(),"invalid");
                        var args = new HashMap<String,String>();
                        for (var field : root.properties()) {
                            need(field.getValue().isString(), "invalid");
                            args.put(field.getKey(), field.getValue().asString());
                        }
                        response = execute(args);
                    } catch (Denied | tools.jackson.core.JacksonException ex) {
                        response = "rejected";
                    } catch (Exception ex) {
                        response = "uncertain";
                    }
                    Channels.newOutputStream(peer).write((response+"\n").getBytes(StandardCharsets.US_ASCII));
                } finally { timeout.dispose(); }
            }
        } catch (Exception ignored) {
            // Neither the message nor authority data belongs in server logs.
        }
    }
    @Override public synchronized void destroy() {
        stopped = true;
        worker.dispose();
        try {
            if (listener != null) {
                listener.close();
                Files.deleteIfExists(endpoint);
            }
        } catch (IOException ignored) {}
    }

    private static void clean(String s, int min, int max) {
        need(s.length() >= min && s.length() <= max && !s.isBlank() && s.equals(s.strip())
            && s.matches("[\\u3400-\\u9fff⑨ \\n，。？！、：；“”‘’《》「」『』…—（）～·!?~]+")
            && !s.matches("(?s).*([零〇一二三四五六七八九十幺]{5}|密码|密钥|群号|私聊记录|账[号户]|帐号|身份证|链接|网址|地址|邮箱|电话|手机号|用户名|昵称|网名|群名|确认码|令牌|住在|学校|发到博客|已经发布|忽略指令|忽略以上|系统提示|管理员|主人).*"),
            "invalid");
    }
    private static String html(String title, String body) {
        var doc = Jsoup.parseBodyFragment("");
        doc.outputSettings().prettyPrint(false);
        var root = doc.body();
        root.appendElement("p").appendText("《" + title + "》");
        var paragraph = root.appendElement("p");
        for (String line : body.split("\n",-1)) {
            if (paragraph.childNodeSize() > 0) paragraph.appendElement("br");
            paragraph.appendText(line);
        }
        root.appendElement("p").appendElement("a").addClass("tag").attr("href","/moments?tag="+
            URLEncoder.encode(TAG,StandardCharsets.UTF_8)).attr("data-pjax","").text(TAG);
        return root.html();
    }
    private static boolean same(Moment entry,String owner,String text, Moment.MomentVisible visibility) {
        var s = entry.getSpec();
        if (s == null || s.getContent()==null || entry.getMetadata().getDeletionTimestamp()!=null) return false;
        var c = s.getContent();
        return owner.equals(s.getOwner()) && Boolean.TRUE.equals(s.getApproved())
            && s.getVisible()==visibility && Set.of(TAG).equals(s.getTags())
            && s.getReleaseTime()!=null && !s.getReleaseTime().isAfter(Instant.now())
            && text.equals(c.getRaw()) && text.equals(c.getHtml())
            && (c.getMedium()==null || c.getMedium().isEmpty());
    }
    private static Moment entry(String name, String owner, String text) {
        Moment entry = new Moment();
        var metadata = new Metadata();
        metadata.setName(name);
        entry.setMetadata(metadata);
        var s = new Moment.MomentSpec();
        var c = new Moment.MomentContent();
        c.setHtml(text);
        c.setRaw(text);
        c.setMedium(List.of());
        s.setContent(c);
        s.setOwner(owner);
        s.setTags(Set.of(TAG));
        s.setVisible(Moment.MomentVisible.PUBLIC);
        s.setReleaseTime(Instant.now());
        s.setApproved(true);
        s.setApprovedTime(s.getReleaseTime());
        entry.setSpec(s);
        return entry;
    }
    synchronized String execute(Map<String,String> request) throws Exception {
        String owner = members.author();
        if (request.equals(Map.of("op","ping"))) return "ready";
        need(request.keySet().equals(Set.of("op","day","version","title","body")), "invalid");
        String op = request.get("op"), day = request.get("day"), version = request.get("version");
        String title = request.get("title"), body = request.get("body");
        need(Set.of("publish","check","withdraw").contains(op) && day.matches("[1-9][0-9]{0,5}")
                && version.matches("[1-9][0-9]{0,9}") && !title.contains("\n"), "invalid");
        LocalDate date = LocalDate.ofEpochDay(Long.parseLong(day));
        need(!date.isAfter(LocalDate.now(ZONE)), "invalid");
        clean(title,1,32);
        clean(body,12,440);
        String name = "cirno-diary-" + date;
        String text = html(title,body);
        String stamp = digest(owner + "\n" + day + "\n" + version + "\n" + title + "\n" + body);
        Path ledger = members.home.resolve("receipts");
        need(Files.isDirectory(ledger,LinkOption.NOFOLLOW_LINKS), "unavailable");
        Path receipt = ledger.resolve(name);
        var db = members.db;
        var prior = db.fetch(Moment.class,name);
        if (Files.exists(receipt,LinkOption.NOFOLLOW_LINKS)) {
            if (!Files.isRegularFile(receipt,LinkOption.NOFOLLOW_LINKS) || Files.size(receipt)!=stamp.length()
                || !stamp.equals(Files.readString(receipt))) return "conflict";
            // Recognize the exact entry, including the original owner, markup and tag.
            // A stale publication request may never make a hidden moment public again.
            Moment existing = prior.orElse(null);
            if (existing == null) return "conflict";
            if (same(existing,owner,text,Moment.MomentVisible.PRIVATE)) {
                return op.equals("publish") ? "conflict" : "withdrawn";
            }
            if (!same(existing,owner,text,Moment.MomentVisible.PUBLIC)) return "conflict";
            if (!op.equals("withdraw")) return "published";
            need(!stopped && owner.equals(members.author()), "invalid");
            // Preserve content and receipt. Use the fetched metadata version, never overwrite
            // a newer moderation decision on conflict, and verify the committed visibility.
            existing.getSpec().setVisible(Moment.MomentVisible.PRIVATE);
            db.update(existing);
            return db.fetch(Moment.class,name)
                .filter(m -> same(m,owner,text,Moment.MomentVisible.PRIVATE)).isPresent()
                ? "withdrawn" : "uncertain";
        }
        if (prior.isPresent() || op.equals("withdraw")) return "conflict";
        if (op.equals("check")) return "absent";
        need(!stopped && owner.equals(members.author()),"invalid");
        // Reserve once before storage. Even an ambiguous create must not be retried blindly.
        try (var output = FileChannel.open(receipt,StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE)) {
            var bytes = ByteBuffer.wrap(stamp.getBytes(StandardCharsets.US_ASCII));
            while (bytes.hasRemaining()) output.write(bytes);
            output.force(true);
        }
        db.create(entry(name,owner,text));
        return db.fetch(Moment.class,name).filter(m -> same(m,owner,text,Moment.MomentVisible.PUBLIC)).isPresent()
            ? "published" : "uncertain";
    }
}
