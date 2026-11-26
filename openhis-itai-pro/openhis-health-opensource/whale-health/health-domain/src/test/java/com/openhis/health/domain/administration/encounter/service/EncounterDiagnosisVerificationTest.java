package com.openhis.health.domain.administration.encounter.service;

import com.openhis.health.domain.administration.encounter.command.BatchUpsertEncounterDiagnosisAssociationCommand;
import com.openhis.health.domain.administration.encounter.entity.EncounterDiagnosis;
import com.openhis.health.domain.administration.encounter.repository.EncounterDiagnosisRepository;
import com.openhis.whale.core.application.exception.BusinessException;
import com.openhis.whale.core.domain.event.IDomainEventPublisher;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import java.util.List;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class EncounterDiagnosisVerificationTest {
    private final EncounterDiagnosisRepository repository = mock(EncounterDiagnosisRepository.class);
    private final EncounterDomainService service = new EncounterDomainService(null, null, null, repository,
        mock(IDomainEventPublisher.class), null);

    private EncounterDiagnosis save(Integer status, EncounterDiagnosis existing) {
        when(repository.findAllByEncounterId(10L)).thenReturn(existing == null ? List.of() : List.of(existing));
        when(repository.saveAll(any())).thenAnswer(call -> call.getArgument(0));
        var row = new BatchUpsertEncounterDiagnosisAssociationCommand.DiagnosisItemCommand();
        row.setConditionDefinitionId(20L);
        row.setVerificationStatusEnum(status);
        row.setPrimaryFlag(true);
        row.setRank(1);
        var item = new BatchUpsertEncounterDiagnosisAssociationCommand.BatchUpsertEncounterDiagnosisAssociationItemCommand();
        item.setEncounterId(10L);
        item.setDiagnosisItems(List.of(row));
        var command = new BatchUpsertEncounterDiagnosisAssociationCommand();
        command.setItem(item);
        service.batchUpsertEncounterDiagnosisAssociation(command);
        ArgumentCaptor<List<EncounterDiagnosis>> captured = ArgumentCaptor.forClass(List.class);
        verify(repository).saveAll(captured.capture());
        return captured.getValue().get(0);
    }

    @ParameterizedTest @ValueSource(ints = {1, 2, 3, 4, 5, 6})
    void explicitStatusSurvivesPersistence(int code) {
        assertEquals(code, save(code, null).getVerificationStatusEnum());
    }

    @Test void omittedNewStatusUsesDocumentedDefault() {
        assertEquals(4, save(null, null).getVerificationStatusEnum());
    }

    @Test void omittedUpdatePreservesProvisionalStatus() {
        var existing = new EncounterDiagnosis();
        existing.setId(30L); existing.setConditionDefinitionId(20L); existing.setVerificationStatusEnum(2);
        assertEquals(2, save(null, existing).getVerificationStatusEnum());
    }

    @Test void omittedUpdateDoesNotInventLegacyCertainty() {
        var existing = new EncounterDiagnosis();
        existing.setId(30L); existing.setConditionDefinitionId(20L);
        assertNull(save(null, existing).getVerificationStatusEnum());
    }

    @ParameterizedTest @ValueSource(ints = {-1, 0, 7, 99})
    void invalidStatusCannotReachRepository(int code) {
        assertThrows(BusinessException.class, () -> save(code, null));
        verify(repository, never()).saveAll(any());
    }
}
