package com.openhis.whale.core.infrastructure.transaction;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ReadListener;
import jakarta.servlet.ServletInputStream;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletRequestWrapper;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.filter.OncePerRequestFilter;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import javax.sql.DataSource;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.HexFormat;

/** Authenticates local evidence context; native authorization is unchanged. */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 50)
public class AgentCaptureFilter extends OncePerRequestFilter {
    public static final String ATTRIBUTE = AgentCaptureFilter.class.getName();
    public record Context(String task, String operation, long epoch, String call) {}
    private final JdbcTemplate jdbc;
    @Autowired(required=false) private AgentCaptureCaches caches;
    public AgentCaptureFilter(DataSource dataSource) { this.jdbc = new JdbcTemplate(dataSource); }
    private static Path keyFile() {
        return Path.of(System.getProperty("openhis.agent.capture.keyfile",
            System.getProperty("user.home") + "/Library/Application Support/OpenHIS-Agent/capture.key"));
    }
    static String digest(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }
    public static String signature(byte[] key, String message) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return HexFormat.of().formatHex(mac.doFinal(message.getBytes(StandardCharsets.UTF_8)));
    }
    private void rejected(HttpServletResponse response, String code) throws IOException {
        response.setStatus(400); response.setContentType("application/json;charset=UTF-8");
        response.getWriter().write("{\"success\":false,\"code\":500,\"errorCode\":\""+code+"\",\"message\":\"执行快照验证失败，业务未提交\"}");
    }
    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
        throws IOException, ServletException {
        if (Files.isRegularFile(keyFile())) {
            response.setHeader("X-OpenHIS-Capture-Version", "1");
            if(caches!=null) caches.refresh();
        }
        String signed = request.getHeader("X-OpenHIS-Capture");
        if (signed == null) { chain.doFilter(request,response); return; }
        Context context;
        byte[] body;
        String bodyHash;
        try {
            if (!"POST".equals(request.getMethod()) || !request.getRequestURI().startsWith("/api/app/")) throw new IllegalArgumentException();
            body = request.getInputStream().readNBytes(1_048_577);
            if (body.length > 1_048_576) throw new IllegalArgumentException();
            String task=request.getHeader("X-OpenHIS-Task"), op=request.getHeader("X-OpenHIS-Operation"), nonce=request.getHeader("X-OpenHIS-Call");
            String epoch=request.getHeader("X-OpenHIS-Epoch"), stamp=request.getHeader("X-OpenHIS-Time");
            if (task==null || op==null || nonce==null || epoch==null || stamp==null ||
                !task.matches("[A-Za-z0-9_-]{1,100}") || !op.matches("[A-Za-z0-9_-]{1,100}") ||
                !nonce.matches("[0-9a-f]{32}") || !epoch.matches("[0-9]{1,18}") || !stamp.matches("[0-9]{1,18}") ||
                Math.abs(Instant.now().getEpochSecond()-Long.parseLong(stamp))>300) throw new IllegalArgumentException();
            if (Files.isSymbolicLink(keyFile())) throw new IllegalArgumentException();
            String key=Files.readString(keyFile()).strip();
            if (!key.matches("[0-9a-f]{64}")) throw new IllegalArgumentException();
            bodyHash=digest(body);
            String text=String.join("\n",request.getMethod(),request.getRequestURI(),bodyHash,task,op,epoch,nonce,stamp);
            if (!MessageDigest.isEqual(signature(key.getBytes(StandardCharsets.UTF_8),text).getBytes(StandardCharsets.US_ASCII),signed.getBytes(StandardCharsets.US_ASCII))) throw new IllegalArgumentException();
            context=new Context(task,op,Long.parseLong(epoch),nonce);
        } catch (Exception error) { rejected(response,"AGENT_CAPTURE_INVALID"); return; }
        try {
            jdbc.update("INSERT INTO openhis_agent_call(call_id,task_id,operation_id,route,body_hash,receiver) VALUES(?,?,?,?,?,'java')",
                context.call(),context.task(),context.operation(),request.getRequestURI(),bodyHash);
        } catch (Exception error) { rejected(response,"AGENT_CAPTURE_REPLAY_OR_UNAVAILABLE"); return; }
        request.setAttribute(ATTRIBUTE,context);
        try { chain.doFilter(new Body(request,body),response); }
        finally {
            jdbc.update("UPDATE openhis_agent_call SET ended_at=now(),http_status=?,bound=? WHERE call_id=?",response.getStatus(),Boolean.TRUE.equals(request.getAttribute(ATTRIBUTE+".bound")),context.call());
        }
    }
    private static class Body extends HttpServletRequestWrapper {
        private final byte[] content;
        Body(HttpServletRequest request,byte[] content) {super(request);this.content=content;}
        @Override public ServletInputStream getInputStream() {
            ByteArrayInputStream input=new ByteArrayInputStream(content);
            return new ServletInputStream() {
                public int read() {return input.read();}
                public boolean isFinished() {return input.available()==0;}
                public boolean isReady() {return true;}
                public void setReadListener(ReadListener listener) {throw new UnsupportedOperationException("Synchronous JSON request");}
            };
        }
        @Override public BufferedReader getReader() {return new BufferedReader(new InputStreamReader(getInputStream(),StandardCharsets.UTF_8));}
    }
}
