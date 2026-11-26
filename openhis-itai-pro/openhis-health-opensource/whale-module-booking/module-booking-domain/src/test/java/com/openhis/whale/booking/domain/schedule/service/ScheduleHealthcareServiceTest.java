/*
 * Copyright © 2026 OpenHIS Contributors
 * SPDX-License-Identifier: LGPL-3.0-or-later
 */
package com.openhis.whale.booking.domain.schedule.service;

import com.openhis.health.domain.share.enums.ScheduleActorKind;
import com.openhis.whale.booking.domain.schedule.command.CreateScheduleCommand;
import com.openhis.whale.booking.domain.schedule.command.ReplaceScheduleActorsCommand;
import com.openhis.whale.booking.domain.schedule.entity.Schedule;
import com.openhis.whale.booking.domain.schedule.repository.ScheduleActorRepository;
import com.openhis.whale.booking.domain.schedule.repository.ScheduleIdentifierRepository;
import com.openhis.whale.booking.domain.schedule.repository.ScheduleRepository;
import com.openhis.whale.core.domain.event.IDomainEventPublisher;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

import java.util.List;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class ScheduleHealthcareServiceTest {

    private final ScheduleRepository schedules = mock(ScheduleRepository.class);
    private final ScheduleActorRepository actors = mock(ScheduleActorRepository.class);
    private final ScheduleDomainService service = new ScheduleDomainService(
        schedules, actors, mock(ScheduleIdentifierRepository.class), mock(IDomainEventPublisher.class));

    @Test
    void creatingSchedulePersistsTheServiceUsedByBooking() {
        CreateScheduleCommand.ScheduleActorItemCommand registrationType = new CreateScheduleCommand.ScheduleActorItemCommand();
        registrationType.setActorType(ScheduleActorKind.HEALTHCARE_SERVICE.getSortOrder().intValue());
        registrationType.setActorId(23L);
        CreateScheduleCommand.CreateScheduleItemCommand item = new CreateScheduleCommand.CreateScheduleItemCommand();
        item.setOrganizationId(5L);
        item.setActors(List.of(registrationType));
        CreateScheduleCommand command = new CreateScheduleCommand();
        command.setItem(item);
        when(schedules.save(any(Schedule.class))).thenAnswer(invocation -> {
            Schedule saved = invocation.getArgument(0);
            saved.setId(9L);
            return saved;
        });

        assertThat(service.createSchedule(command)).isEqualTo(9L);
        ArgumentCaptor<Schedule> saved = ArgumentCaptor.forClass(Schedule.class);
        verify(schedules).save(saved.capture());
        assertThat(saved.getValue().getHealthcareServiceId()).isEqualTo(23L);
    }

    @Test
    void changingTheRegistrationTypeUpdatesTheScheduleHeader() {
        Schedule existing = new Schedule();
        existing.setId(9L);
        existing.initDraft();
        existing.setHealthcareServiceId(23L);
        when(schedules.findById(9L)).thenReturn(Optional.of(existing));
        ReplaceScheduleActorsCommand.ScheduleActorItemCommand registrationType =
            new ReplaceScheduleActorsCommand.ScheduleActorItemCommand();
        registrationType.setActorType(ScheduleActorKind.HEALTHCARE_SERVICE.getSortOrder().intValue());
        registrationType.setActorId(24L);
        ReplaceScheduleActorsCommand.ReplaceScheduleActorsItemCommand item =
            new ReplaceScheduleActorsCommand.ReplaceScheduleActorsItemCommand();
        item.setScheduleId(9L);
        item.setActors(List.of(registrationType));
        ReplaceScheduleActorsCommand command = new ReplaceScheduleActorsCommand();
        command.setItem(item);

        service.replaceScheduleActors(command);

        verify(schedules).save(existing);
        assertThat(existing.getHealthcareServiceId()).isEqualTo(24L);
    }
}
