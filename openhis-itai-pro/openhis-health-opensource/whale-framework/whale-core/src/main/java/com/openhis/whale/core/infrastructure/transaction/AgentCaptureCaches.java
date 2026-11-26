package com.openhis.whale.core.infrastructure.transaction;

import com.openhis.whale.core.infrastructure.cache.CacheManager;
import com.openhis.whale.core.infrastructure.cache.IndexedCacheService;
import org.springframework.context.ApplicationContext;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import javax.sql.DataSource;

/** Refreshes native lookup caches after an atomic replay in the local DB. */
@Component
public class AgentCaptureCaches {
    private final JdbcTemplate jdbc;
    private final ApplicationContext context;
    private final CacheManager caches;
    private long epoch = -1;
    public AgentCaptureCaches(DataSource source, ApplicationContext context, CacheManager caches) {
        this.jdbc=new JdbcTemplate(source); this.context=context; this.caches=caches;
    }
    public synchronized void refresh() {
        Long current=jdbc.queryForObject("SELECT epoch FROM openhis_agent_cache_epoch WHERE id=1",Long.class);
        if(current==null || current==epoch) return;
        caches.getPermissionCache().invalidateAll(); caches.getUserCache().invalidateAll();
        caches.getTenantCache().invalidateAll(); caches.getSettingCache().invalidateAll();
        context.getBeansOfType(IndexedCacheService.class).values().forEach(IndexedCacheService::clear);
        // Keep whale-core independent of the optional health module. This is
        // its existing public cache invalidation contract, not a business API.
        if(context.containsBean("terminologyOptionLoader")) {
            Object loader=context.getBean("terminologyOptionLoader");
            try {loader.getClass().getMethod("evictAll").invoke(loader);}
            catch(ReflectiveOperationException error) {throw new IllegalStateException("Native option cache could not be refreshed",error);}
        }
        epoch=current;
    }
}
