package com.openhis.health.application.shared.diagnosis;

import com.openhis.health.domain.administration.encounter.service.EncounterQueryService;
import com.openhis.health.domain.administration.encounter.queries.model.EncounterDiagnosisQueryModel;
import com.openhis.health.domain.clinical.conditiondefinition.service.ConditionDefinitionQueryService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import java.util.List;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class DiagnosisVerificationRoundTripTest {
    @ParameterizedTest @ValueSource(ints = {1, 2, 3, 4, 5, 6})
    void snapshotAndParserRetainEachState(int status) {
        var encounter = mock(EncounterQueryService.class);
        var definitions = mock(ConditionDefinitionQueryService.class);
        var row = new EncounterDiagnosisQueryModel();
        row.setDiagnosisId(30L); row.setConditionDefinitionId(20L); row.setVerificationStatusEnum(status);
        when(encounter.listEncounterDiagnoses(10L)).thenReturn(List.of(row));
        when(definitions.getConditionDefinitionListByIds(anyList())).thenReturn(List.of());
        var snapshot = new EncounterDiagnosisSnapshotAssembler(encounter, definitions).buildSnapshot(10L);
        var actual = new DiagnosisJsonSnapshotParser(new com.fasterxml.jackson.databind.ObjectMapper()).parse(snapshot.diagnosisJson()).get(0);
        assertEquals(status, actual.getVerificationStatusEnum());
        if (status == 2) assertEquals("疑似", actual.getVerificationStatusEnumText());
    }

    @Test void legacyMissingStateIsNotConfirmed() {
        var encounter = mock(EncounterQueryService.class);
        var definitions = mock(ConditionDefinitionQueryService.class);
        var row = new EncounterDiagnosisQueryModel(); row.setDiagnosisId(30L); row.setConditionDefinitionId(20L);
        when(encounter.listEncounterDiagnoses(10L)).thenReturn(List.of(row));
        when(definitions.getConditionDefinitionListByIds(anyList())).thenReturn(List.of());
        var snapshot = new EncounterDiagnosisSnapshotAssembler(encounter, definitions).buildSnapshot(10L);
        var actual = new DiagnosisJsonSnapshotParser(new com.fasterxml.jackson.databind.ObjectMapper()).parse(snapshot.diagnosisJson()).get(0);
        assertNull(actual.getVerificationStatusEnum());
        assertEquals("历史未记录", actual.getVerificationStatusEnumText());
    }
    @ParameterizedTest @ValueSource(ints = {1, 2, 3, 4, 5, 6})
    void bothDoctorStationMappersPropagateVerification(int code) {
        var outpatient = new com.openhis.health.application.outpatient.doctorstation.diagnosis.request.SaveEncounterDiagnosisRequest();
        var opRow = new com.openhis.health.application.outpatient.doctorstation.diagnosis.request.SaveEncounterDiagnosisChildRequest();
        opRow.setConditionDefinitionId(20L).setVerificationStatusEnum(code);
        outpatient.setEncounterId(10L).setDiagnosisChildList(List.of(opRow));
        var opCommand = new com.openhis.health.application.outpatient.doctorstation.diagnosis.mapper.DoctorStationDiagnosisMapperImpl(null, null)
            .toBatchUpsertEncounterDiagnosisAssociationCommand(outpatient, 1L);
        assertEquals(code, opCommand.resolveItems().get(0).getDiagnosisItems().get(0).getVerificationStatusEnum());
        var inpatient = new com.openhis.health.application.inpatient.doctorstation.diagnosis.request.SaveEncounterDiagnosisRequest();
        var ipRow = new com.openhis.health.application.inpatient.doctorstation.diagnosis.request.SaveEncounterDiagnosisChildRequest();
        ipRow.setConditionDefinitionId(20L).setVerificationStatusEnum(code).setIptDiseaseTypeCode("1");
        inpatient.setEncounterId(10L).setDiagnosisChildList(List.of(ipRow));
        var ipCommand = new com.openhis.health.application.inpatient.doctorstation.diagnosis.mapper.InpatientDoctorStationDiagnosisMapperImpl(null)
            .toBatchUpsertEncounterDiagnosisAssociationCommand(inpatient, 1L);
        assertEquals(code, ipCommand.resolveItems().get(0).getDiagnosisItems().get(0).getVerificationStatusEnum());
    }

}
