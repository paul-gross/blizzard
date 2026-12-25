use fleet_cli_domain::status as application;

use crate::{api, view};
use application::{Page, StatusSource};
use fleet_cli_core::{Failure, Input};
use fleet_cli_domain::status::{Chunk, Connection, Cost, Decline, Question, Retirement, Runner};

pub(crate) fn run(i: &Input, client: &api::ports::Queue) -> Result<String, Failure> {
    let mut hub = Hub {
        client,
        raw: i.has("json").then(view::RawStatus::default),
    };
    let status = application::read(&mut hub, i.arg("project")).map_err(|error| match error {
        application::Error::Source(failure) => failure,
        application::Error::RepeatedCursor => {
            Failure::local("GET /chunks: repeated pagination cursor")
        }
    })?;
    Ok(match hub.raw {
        Some(raw) => view::json(raw),
        None => view::lines(status),
    })
}

struct Hub<'a> {
    client: &'a api::ports::Queue,
    // Retain original responses only for lossless machine output.
    raw: Option<view::RawStatus>,
}

impl StatusSource for Hub<'_> {
    type Error = Failure;

    fn chunks(&mut self, project: Option<&str>, cursor: Option<&str>) -> Result<Page, Failure> {
        let mut page = api::chunks(
            self.client,
            None,
            cursor,
            Some(crate::listing::CHUNK_PAGE as _),
            project,
        )?;
        if let Some(raw) = &mut self.raw {
            raw.chunks.append(
                page.raw["chunks"]
                    .as_array_mut()
                    .expect("decoded chunk list"),
            );
        }
        Ok(Page {
            chunks: page
                .value
                .chunks
                .into_iter()
                .map(|c| Chunk {
                    id: c.chunk_id,
                    status: c.status,
                    node: c.current_node_id,
                    blocked_on: c.blocked.map(|b| b.prerequisite_chunk_id),
                    cost: Cost::new(
                        c.cost.cost_usd,
                        c.cost.estimated_cost_usd,
                        c.cost.cost_partial,
                    ),
                })
                .collect(),
            next: page.value.next_cursor,
        })
    }

    fn runners(&mut self) -> Result<Vec<Runner>, Failure> {
        let answer = api::runners(self.client, None)?;
        if let Some(raw) = &mut self.raw {
            raw.runners = answer.raw;
        }
        Ok(answer.value.runners.into_iter().map(runner).collect())
    }

    fn questions(&mut self, project: Option<&str>) -> Result<Vec<Question>, Failure> {
        let answer = api::questions(self.client, project)?;
        if let Some(raw) = &mut self.raw {
            raw.questions = answer.raw;
        }
        Ok(answer
            .value
            .into_iter()
            .map(|q| Question {
                id: q.question_id,
                chunk_id: q.chunk_id,
                text: q.question,
                options: q.options,
            })
            .collect())
    }

    fn all_time_spend(&mut self, project: Option<&str>) -> Result<Cost, Failure> {
        let answer = api::spend(self.client, project, "1970-01-01T00:00:00+00:00", None)?;
        if let Some(raw) = &mut self.raw {
            raw.spend = answer.raw;
        }
        let s = answer.value;
        Ok(Cost::new(s.cost_usd, s.estimated_cost_usd, s.cost_partial))
    }
}

/// Reads one registry row into the fleet's runner: connection and availability are the domain's.
pub(crate) fn runner(r: api::RunnerRegistryView) -> Runner {
    let connection = connection(&r.connection, r.online);
    let declines = r.declining.into_iter().map(|d| Decline {
        kind: d.lever_kind,
        detail: d.detail,
        subscription: d.subscription,
        until: d.until,
    });
    Runner {
        id: r.runner_id,
        name: r.runner_name,
        workspace: r.workspace_id,
        connection,
        availability: connection.availability(
            r.hub_paused,
            r.locally_paused,
            r.locally_paused_reason,
            declines,
        ),
        retirement: r.retired.then_some(Retirement {
            at: r.retired_at,
            by: r.retired_by,
        }),
    }
}

pub(crate) fn connection(state: &str, online: bool) -> Connection {
    Connection::new(state == "never_connected", online)
}
