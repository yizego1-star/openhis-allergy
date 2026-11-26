package com.openhis.whale.identity.application;

import com.openhis.whale.core.application.ILoginOrganizationScopeQuery;
import com.openhis.whale.core.application.IApplicationConfigurationAppService;
import com.openhis.whale.core.application.dto.ApplicationConfigurationDto;
import com.openhis.whale.core.application.dto.LoginOrganizationOption;
import com.openhis.whale.core.infrastructure.multitenancy.PlatformTenantAccessPolicy;
import com.openhis.whale.core.infrastructure.multitenancy.TenantContext;
import com.openhis.whale.core.application.exception.BusinessException;
import com.openhis.whale.identity.application.session.LoginSessionContext;
import com.openhis.whale.identity.infrastructure.repository.UserOrganizationUnitRepository;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import java.util.List;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

@ExtendWith(MockitoExtension.class)
class AuthHospitalScopeTest {
    @InjectMocks AuthAppService service;
    @Mock LoginSessionContext loginSession;
    @Mock TenantContext tenantContext;
    @Mock PlatformTenantAccessPolicy platformTenantAccessPolicy;
    @Mock ILoginOrganizationScopeQuery loginOrganizationScopeQuery;
    @Mock UserOrganizationUnitRepository userOrganizationUnitRepository;
    @Mock IApplicationConfigurationAppService applicationConfigurationAppService;

    void authenticated() {
        when(loginSession.isAuthenticated()).thenReturn(true);
        when(loginSession.getCurrentUserId()).thenReturn(11L);
        when(tenantContext.getCurrentTenantId()).thenReturn(1L);
    }
    @Test void administrator_can_enter_hospital_without_department_or_new_assignments() {
        authenticated();
        when(platformTenantAccessPolicy.isPlatformAdmin(11L)).thenReturn(true);
        when(loginSession.getSessionHospitalId()).thenReturn(22L);
        when(loginOrganizationScopeQuery.belongsToHospital(22L,22L)).thenReturn(true);
        service.skipOrganizationUnitSelection();
        verify(loginSession).clearOrganizationUnit();
        verifyNoInteractions(userOrganizationUnitRepository);
    }
    @Test void administrator_still_requires_a_hospital() {
        authenticated();
        when(platformTenantAccessPolicy.isPlatformAdmin(11L)).thenReturn(true);
        when(loginSession.getSessionHospitalId()).thenReturn(null);
        when(loginOrganizationScopeQuery.listActiveHospitalOrganizations()).thenReturn(List.of(new LoginOrganizationOption()));
        assertThrows(BusinessException.class,service::skipOrganizationUnitSelection);
        verify(loginSession,never()).clearOrganizationUnit();
    }
    @Test void empty_tenant_admin_can_still_initialize_the_hospital() {
        authenticated();
        when(platformTenantAccessPolicy.isPlatformAdmin(11L)).thenReturn(true);
        when(loginSession.getSessionHospitalId()).thenReturn(null);
        service.skipOrganizationUnitSelection();
        verify(loginSession).clearOrganizationUnit();
    }
    @Test void administrator_cannot_use_a_non_hospital_scope() {
        authenticated();
        when(platformTenantAccessPolicy.isPlatformAdmin(11L)).thenReturn(true);
        when(loginSession.getSessionHospitalId()).thenReturn(22L);
        assertThrows(BusinessException.class,service::skipOrganizationUnitSelection);
        verify(loginSession,never()).clearOrganizationUnit();
    }
    @Test void unauthenticated_requests_cannot_change_scope() {
        assertThrows(BusinessException.class,service::skipOrganizationUnitSelection);
        verify(loginSession,never()).clearOrganizationUnit();
    }
    @Test void scope_response_uses_server_identity_and_preserves_long_ids() {
        authenticated();
        when(loginSession.getSessionHospitalId()).thenReturn(322663105141149696L);
        when(loginSession.getCurrentOrganizationUnitId()).thenReturn(null);
        when(platformTenantAccessPolicy.isPlatformAdmin(11L)).thenReturn(true);
        var scope=service.getCurrentLoginScope();
        assertEquals("1",scope.get("tenantId"));
        assertEquals("322663105141149696",scope.get("hospitalId"));
        assertNull(scope.get("organizationUnitId"));
        assertEquals(true,scope.get("platformAdmin"));
    }
    @Test void configuration_refresh_uses_verified_user_and_tenant_not_empty_overload_arguments() {
        authenticated();
        var config=new ApplicationConfigurationDto();
        when(applicationConfigurationAppService.get(11L,1L)).thenReturn(config);
        assertSame(config,service.getCurrentApplicationConfiguration());
        verify(applicationConfigurationAppService).get(11L,1L);
    }
    @Test void anonymous_configuration_refresh_is_rejected() {
        assertThrows(BusinessException.class,service::getCurrentApplicationConfiguration);
        verifyNoInteractions(applicationConfigurationAppService);
    }
}
