package com.openhis.whale.core.infrastructure.transaction;

import org.junit.jupiter.api.*;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import javax.sql.DataSource;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.sql.*;
import java.time.Instant;
import java.util.concurrent.atomic.AtomicBoolean;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class AgentCaptureFilterTest {
    @TempDir Path temp;
    String previous;
    final String key="a".repeat(64);
    DataSource source;
    @BeforeEach void setup() throws Exception {
        previous=System.getProperty("openhis.agent.capture.keyfile");
        Path path=temp.resolve("capture.key");Files.writeString(path,key);
        System.setProperty("openhis.agent.capture.keyfile",path.toString());
        source=mock(DataSource.class);Connection connection=mock(Connection.class);
        PreparedStatement statement=mock(PreparedStatement.class);
        when(source.getConnection()).thenReturn(connection);when(connection.prepareStatement(anyString())).thenReturn(statement);
        when(statement.executeUpdate()).thenReturn(1);
    }
    @AfterEach void restore() {
        if(previous==null)System.clearProperty("openhis.agent.capture.keyfile");
        else System.setProperty("openhis.agent.capture.keyfile",previous);
    }
    MockHttpServletRequest request(String body) throws Exception {
        MockHttpServletRequest request=new MockHttpServletRequest("POST","/api/app/patient/create");
        request.setContent(body.getBytes(StandardCharsets.UTF_8));
        String stamp=Long.toString(Instant.now().getEpochSecond());
        request.addHeader("X-OpenHIS-Task","task_1");request.addHeader("X-OpenHIS-Operation","op_2");
        request.addHeader("X-OpenHIS-Epoch","3");request.addHeader("X-OpenHIS-Call","1".repeat(32));request.addHeader("X-OpenHIS-Time",stamp);
        String message=String.join("\n","POST",request.getRequestURI(),AgentCaptureFilter.digest(request.getContentAsByteArray()),"task_1","op_2","3","1".repeat(32),stamp);
        request.addHeader("X-OpenHIS-Capture",AgentCaptureFilter.signature(key.getBytes(StandardCharsets.UTF_8),message));
        return request;
    }
    @Test void signedUtf8BodyIsPreservedAndBound() throws Exception {
        String body="{\"name\":\"测试患者\"}";MockHttpServletRequest request=request(body);MockHttpServletResponse response=new MockHttpServletResponse();
        AtomicBoolean ran=new AtomicBoolean();
        new AgentCaptureFilter(source).doFilter(request,response,(r,s)->{
            assertEquals(body,new String(r.getInputStream().readAllBytes(),StandardCharsets.UTF_8));
            AgentCaptureFilter.Context context=(AgentCaptureFilter.Context)r.getAttribute(AgentCaptureFilter.ATTRIBUTE);
            assertEquals("task_1",context.task());assertEquals(3,context.epoch());ran.set(true);
        });
        assertTrue(ran.get());assertEquals("1",response.getHeader("X-OpenHIS-Capture-Version"));verify(source,times(2)).getConnection();
    }
    @Test void tamperedBodyNeverReachesBusinessOrDatabase() throws Exception {
        MockHttpServletRequest request=request("{}");request.setContent("{\"changed\":true}".getBytes(StandardCharsets.UTF_8));
        MockHttpServletResponse response=new MockHttpServletResponse();
        new AgentCaptureFilter(source).doFilter(request,response,(r,s)->fail("must not execute"));
        assertEquals(400,response.getStatus());assertTrue(response.getContentAsString().contains("AGENT_CAPTURE_INVALID"));verifyNoInteractions(source);
    }
    @Test void nonceFailureNeverExecutesBusiness() throws Exception {
        when(source.getConnection()).thenThrow(new SQLException("duplicate nonce"));
        MockHttpServletResponse response=new MockHttpServletResponse();
        new AgentCaptureFilter(source).doFilter(request("{}"),response,(r,s)->fail("must not execute"));
        assertEquals(400,response.getStatus());assertTrue(response.getContentAsString().contains("AGENT_CAPTURE_REPLAY_OR_UNAVAILABLE"));
    }
    @Test void ordinaryNativeRequestsKeepTheirOriginalBody() throws Exception {
        MockHttpServletRequest request=new MockHttpServletRequest("POST","/api/app/patient/create");request.setContent("{}".getBytes(StandardCharsets.UTF_8));
        new AgentCaptureFilter(source).doFilter(request,new MockHttpServletResponse(),(r,s)->assertEquals("{}",new String(r.getInputStream().readAllBytes(),StandardCharsets.UTF_8)));
        verifyNoInteractions(source);
    }
}
