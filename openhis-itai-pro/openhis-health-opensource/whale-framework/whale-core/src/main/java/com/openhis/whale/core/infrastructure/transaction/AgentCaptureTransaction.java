package com.openhis.whale.core.infrastructure.transaction;

import com.openhis.whale.core.application.exception.BusinessException;
import jakarta.persistence.EntityManager;
import jakarta.persistence.PersistenceContext;
import org.springframework.stereotype.Component;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;

/** Binds evidence inside the original transaction, before business mutation. */
@Component
public class AgentCaptureTransaction {
    @PersistenceContext private EntityManager entityManager;
    public void bind() {
        if (!(RequestContextHolder.getRequestAttributes() instanceof ServletRequestAttributes attributes)) return;
        Object value=attributes.getRequest().getAttribute(AgentCaptureFilter.ATTRIBUTE);
        if (!(value instanceof AgentCaptureFilter.Context context)) return;
        Number result=(Number)entityManager.createNativeQuery("SELECT openhis_agent_bind(:task,:operation,:call,:epoch)")
            .setParameter("task",context.task()).setParameter("operation",context.operation())
            .setParameter("call",context.call()).setParameter("epoch",context.epoch()).getSingleResult();
        if (result.intValue()==0) throw new BusinessException("AGENT_TASK_ARCHIVED","此执行任务已撤销，业务未提交");
        if (result.intValue()!=1) throw new BusinessException("AGENT_PREVIEW_STALE","任务经过撤销或恢复，请重新准备操作");
        attributes.getRequest().setAttribute(AgentCaptureFilter.ATTRIBUTE+".bound",Boolean.TRUE);
    }
}
