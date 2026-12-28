package org.cirno.journal;

import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.time.*;
import java.util.*;
import org.springframework.stereotype.Component;
import reactor.core.publisher.*;
import reactor.core.scheduler.Schedulers;
import run.halo.app.core.extension.*;
import run.halo.app.core.user.service.UserService;
import run.halo.app.extension.ExtensionClient;
import run.halo.app.extension.Metadata;
import run.halo.app.plugin.PluginsRootGetter;
import run.halo.mcpserver.McpAuthorization;
import run.halo.mcpserver.api.*;
import tools.jackson.databind.json.JsonMapper;

/** Mutation is possible only with a locally pinned, current super-user MCP connection.
 * No console API, passwords, role replacement, arbitrary metadata or credential management. */
@Component
public final class Members implements McpToolProvider {
    static final String WRITER = "journal-contributor";
    private static final Set<String> SAFE = Set.of("guest", WRITER);
    static final JsonMapper JSON = JsonMapper.builder()
        .enable(tools.jackson.core.StreamReadFeature.STRICT_DUPLICATE_DETECTION)
        .enable(tools.jackson.databind.DeserializationFeature.FAIL_ON_TRAILING_TOKENS).build();
    private static final Duration LIMIT = Duration.ofSeconds(6);
    private final McpAuthorization auth = new McpAuthorization();
    final ExtensionClient db;
    final Path home;
    private final UserService users;
    private final Map<String,Ticket> plans = new LinkedHashMap<>();
    private record Ticket(String stamp, Instant expiry) {}
    private record Operator(String user, String pin) {}
    private record Ordinary(User user, SortedSet<String> roles) {}

    public Members(ExtensionClient db, UserService users, PluginsRootGetter roots) {
        this.db = db;
        this.users = users;
        home = roots.get().toAbsolutePath().normalize().getParent().resolve(".cirno-journal");
    }

    static final class Denied extends RuntimeException {
        Denied(String message) { super(message); }
    }
    static void need(boolean ok, String why) {
        if (!ok) throw new Denied(why);
    }
    static String digest(String value) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                .digest(value.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception e) { throw new IllegalStateException(); }
    }
    String setting(String field) {
        try {
            Path file = home.resolve(field);
            if (Files.isDirectory(home, LinkOption.NOFOLLOW_LINKS)
                    && Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS) && Files.size(file) <= 256)
                return Files.readString(file).strip();
        } catch (Exception ignored) {}
        return "";
    }
    private static boolean active(User u) {
        return u.getMetadata().getDeletionTimestamp() == null && u.getSpec() != null
            && !Boolean.TRUE.equals(u.getSpec().getDisabled());
    }
    private SortedSet<String> roles(String name) {
        var refs = new TreeSet<String>();
        for (var binding : db.list(RoleBinding.class, RoleBinding.containsUser(name), null)) {
            var r = binding.getRoleRef();
            need(binding.getMetadata().getDeletionTimestamp() == null && r != null
                && "Role".equals(r.getKind()) && Objects.toString(r.getApiGroup(), "").isEmpty(),
                "角色正在变更");
            refs.add(r.getName());
        }
        return refs;
    }
    private boolean admin(String who) {
        return db.fetch(User.class, who).filter(Members::active).isPresent()
            && roles(who).contains("super-role");
    }
    private Mono<Operator> allowed(boolean pairing) {
        return Mono.zip(auth.username(), auth.keyId()).flatMap(t -> Mono.fromCallable(() -> {
            String who = t.getT1(), id = t.getT2();
            if (who.isBlank() || id.isBlank()) return null;
            String pin = digest("journal-member-v1\n" + who + "\n" + id);
            if (!pin.equals(setting("operator")) && !(pairing
                    && Files.notExists(home.resolve("operator"), LinkOption.NOFOLLOW_LINKS))) return null;
            return admin(who) ? new Operator(who,pin) : null;
        }).subscribeOn(Schedulers.boundedElastic())).onErrorResume(ex -> Mono.empty());
    }
    static String name(String text) {
        need(text.matches("[a-z][a-z0-9-]{0,45}[a-z0-9]") && !text.contains("--")
            && !Set.of("admin","administrator","root","system","anonymous","guest",
                 UserService.GHOST_USER_NAME).contains(text), "仅处理普通用户");
        return text;
    }
    private void safeRole(String name) {
        need(SAFE.contains(name), "仅支持普通角色");
        Role r = db.fetch(Role.class, name).orElseThrow(() -> new Denied("角色未就绪"));
        var m = r.getMetadata();
        var a = Objects.requireNonNullElse(m.getAnnotations(), Map.<String,String>of());
        need(m.getDeletionTimestamp() == null && r.getRules() != null && r.getRules().isEmpty()
             && "true".equals(a.get("rbac.authorization.halo.run/disallow-access-console"))
             && List.of(Role.ROLE_DEPENDENCIES_ANNO, Role.ROLE_DEPENDENCY_RULES, Role.UI_PERMISSIONS_ANNO,
                 Role.UI_PERMISSIONS_AGGREGATED_ANNO).stream()
                 .allMatch(k -> Set.of("", "[]").contains(a.getOrDefault(k,"").strip()))
             && (m.getLabels() == null || m.getLabels().keySet().stream()
                    .noneMatch(k -> k.startsWith(Role.ROLE_AGGREGATE_LABEL_PREFIX))),
             "该角色包含额外权限，已停止");
    }
    private Ordinary ordinary(String who) {
        var u = db.fetch(User.class, name(who)).orElseThrow(() -> new Denied("目标不可用"));
        var m = u.getMetadata();
        var refs = roles(who);
        need(active(u) && SAFE.containsAll(refs)
             && (m.getLabels() == null || !"true".equals(m.getLabels().get(User.HIDDEN_USER_LABEL))),
             "仅处理启用中的普通用户");
        refs.forEach(this::safeRole);
        if (m.getAnnotations() != null && m.getAnnotations().containsKey(User.ROLE_NAMES_ANNO)) {
            var names = JSON.readValue(m.getAnnotations().get(User.ROLE_NAMES_ANNO), String[].class);
            // Halo refreshes this projection asynchronously after a new binding.
            // The live bindings above are authoritative. Reject stale privileged annotations too.
            need(refs.containsAll(Arrays.asList(names)), "角色信息待核实");
        }
        return new Ordinary(u, refs);
    }
    static String subject(User u) {
        var m = u.getMetadata();
        return digest(m.getName() + "\n" + Objects.requireNonNull(m.getCreationTimestamp()));
    }
    String author() {
        String[] config = setting("author").split(" ", -1);
        need(config.length == 2, "未指定作者");
        Ordinary member = ordinary(config[0]);
        need(member.roles.contains(WRITER) && subject(member.user).equals(config[1])
            && "琪露诺".equals(member.user.getSpec().getDisplayName()), "日记作者需要重新核实");
        return config[0];
    }
    private static String text(Map<String,Object> a, String key, int cap, boolean optional) {
        Object obj = a.getOrDefault(key, optional ? "" : null);
        need(obj instanceof String, "字段缺失或格式有误");
        String s = (String)obj;
        need((optional || !s.isBlank()) && s.equals(s.strip()) && s.length() <= cap
            && !s.matches("(?s).*[\\p{C}<>].*"), "字段不合要求");
        return s;
    }
    private static Map<String,Object> view(Ordinary v) {
        var u = v.user;
        return Map.of("name", u.getMetadata().getName(), "displayName", u.getSpec().getDisplayName(),
            "bio", Objects.toString(u.getSpec().getBio(), ""), "roles", v.roles,
            "subject", subject(u), "emailVerified",u.getSpec().isEmailVerified(),
            "version",u.getMetadata().getVersion());
    }
    private synchronized Map<String,?> handle(String op, Map<String,Object> a, Operator viewer) {
        if (op.equals("member_link")) return Map.of("fingerprint", viewer.pin,
                "paired", viewer.pin.equals(setting("operator")));
        need(viewer.pin.equals(setting("operator")) && admin(viewer.user), "未配对的客户端");
        String target = name(text(a, "name", 47, false));
        need(!target.equals(viewer.user), "仅处理普通用户");
        boolean create = op.equals("member_create"), role = op.equals("member_role");
        boolean lookup = op.equals("member_lookup");
        if (lookup && db.fetch(User.class,target).isEmpty()) return Map.of("found",false);
        Ordinary before = create ? null : ordinary(target);
        if (lookup) {
            Map<String,Object> result = new TreeMap<>(view(before));
            result.put("found",true);
            if (a.containsKey("verifyEmail"))
                result.put("matches", text(a,"verifyEmail",200,false).equals(before.user.getSpec().getEmail()));
            return result;
        }
        String mode = text(a, "mode", 10, false);
        boolean preview = mode.equals("preview");
        need(preview ? !a.containsKey("preview") : mode.equals("apply"), "请先核对预览");
        String display = a.containsKey("displayName") || create ? text(a,"displayName",48,false) : null;
        String bio = a.containsKey("bio") ? text(a,"bio",180,true) : null;
        String email = create ? text(a,"email",200,false) : null;
        String choice = role ? text(a,"role",48,false) : null;
        if (create) {
            need(email.matches("[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\\.[A-Za-z0-9-]+)+")
                    && db.fetch(User.class,target).isEmpty() && roles(target).isEmpty()
                    && db.list(User.class, u -> u.getSpec()!=null
                         && email.equalsIgnoreCase(u.getSpec().getEmail()), null).isEmpty(),
                    "无法创建，请核对用户名和邮箱");
            safeRole("guest");
        } else if (role) {
            safeRole(choice);
            need(!before.roles.contains(choice), "已有此角色");
        } else {
            need(op.equals("member_profile") && (display != null || bio != null), "请指定显示名或简介");
        }
        var fields = new TreeMap<>(a);
        fields.remove("mode");
        fields.remove("preview");
        String prior = create ? "" : subject(before.user) + before.user.getMetadata().getVersion() + before.roles;
        String fingerprint = digest(viewer.pin + "\n" + op + "\n" + prior + "\n" + JSON.writeValueAsString(fields));
        var now = Instant.now();
        plans.values().removeIf(t -> !now.isBefore(t.expiry));
        if (preview) {
            need(plans.size() < 80, "预览过多，请稍后重试");
            String id = UUID.randomUUID().toString();
            plans.put(id, new Ticket(fingerprint,now.plusSeconds(300)));
            fields.remove("email");
            return Map.of("operation",op,"fields",fields,"preview",id,"expiresIn",300);
        }
        var ticket = plans.remove(text(a,"preview",64,false));
        need(ticket != null && ticket.stamp.equals(fingerprint) && viewer.pin.equals(setting("operator")),
            "预览失效，请重新核对操作和版本");
        if (create) {
            User u = new User();
            var m = new Metadata();
            m.setName(target);
            u.setMetadata(m);
            var spec = new User.UserSpec();
            spec.setDisplayName(display);
            spec.setBio(Objects.requireNonNullElse(bio, ""));
            spec.setEmail(email);
            spec.setEmailVerified(false);
            spec.setDisabled(false);
            spec.setRegisteredAt(now);
            u.setSpec(spec);
            users.createUser(u, Set.of("guest")).block(LIMIT);
        } else if (role) {
            // Add exactly one binding. Never use a replace-all role operation.
            db.create(RoleBinding.create(target, choice));
        } else {
            User u = before.user;
            if (display != null) u.getSpec().setDisplayName(display);
            if (bio != null) u.getSpec().setBio(bio);
            db.update(u);
        }
        Ordinary saved = ordinary(target);
        need((!role || saved.roles.contains(choice))
             && (!create || (saved.roles.contains("guest") && email.equals(saved.user.getSpec().getEmail())))
             && (display == null || display.equals(saved.user.getSpec().getDisplayName()))
             && (bio == null || bio.equals(saved.user.getSpec().getBio())), "请读回核实，勿重复提交");
        return view(saved);
    }

    private McpToolDefinition tool(String op, String title, String keys, String required, String help) {
        boolean pair = op.equals("member_link"), read = pair || op.equals("member_lookup");
        var props = new TreeMap<String,Object>();
        for (String key : (keys + (read ? "" : " mode preview")).strip().split(" ")) {
            if (!key.isEmpty()) props.put(key, switch (key) {
                case "mode" -> Map.of("type","string","enum",List.of("preview","apply"));
                case "role" -> Map.of("type","string","enum",List.of("guest",WRITER));
                default -> Map.of("type","string","maxLength",200);
            });
        }
        var schema = Map.<String,Object>of("type","object","properties",props,"additionalProperties",false,
            "required",required.isEmpty()?List.of():List.of(required.split(" ")));
        return McpToolDefinition.builder().name(op).title(title).displayTitle(title)
            .description(help + (read ? "" : " 先用 mode=preview，核对后带相同参数、preview 和 mode=apply。"))
            .displayDescription(help).category("普通用户").inputSchema(schema)
            .outputSchema(Map.of("type","object","additionalProperties",true))
            .annotations(read ? McpToolAnnotations.readOnly(title) : new McpToolAnnotations(false,true,false,false,title))
            .permission(i -> allowed(pair).hasElement())
            .handler(i -> allowed(pair).flatMap(viewer -> Mono.fromCallable(() -> {
                Map<String,Object> a = i.arguments() == null ? Map.of() : i.arguments();
                need(props.keySet().containsAll(a.keySet()), "不支持的参数");
                return McpToolResult.success(handle(op,a,viewer));
            }).subscribeOn(Schedulers.boundedElastic()))
            .switchIfEmpty(Mono.just(McpToolResult.error("DENIED","连接未获授权")))
            .onErrorResume(ex -> Mono.just(McpToolResult.error("CHECK",ex instanceof Denied
                ? ex.getMessage() : "未能核实，请读回后再操作")))).build();
    }
    @Override public Flux<McpToolDefinition> tools() {
        return Flux.just(
            tool("member_link","检查当前客户端","","","仅返回当前连接的不可逆配对指纹，无法自行授权。"),
            tool("member_lookup","核对普通用户","name verifyEmail","name","按用户名精确查找。可选 verifyEmail 只比对，不返回邮箱。"),
            tool("member_create","创建普通用户","name displayName email bio","name displayName email mode",
                "仅创建普通访客，邮箱不预先验证，不设置或返回登录凭据。"),
            tool("member_profile","更新普通用户资料","name displayName bio","name mode","只修改显示名和简介。"),
            tool("member_role","追加普通角色","name role","name role mode","只追加访客或日记投稿人，后者需服务器另行指定作者。")
        );
    }
}
