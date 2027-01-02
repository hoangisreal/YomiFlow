//! A replay miss is terminal, never a reason to call a live model.
mod agy;
pub use agy::{Agy, HELIUM_LOW};
use serde::{Deserialize, Serialize};
use std::{
    collections::{HashMap, VecDeque},
    io::BufRead,
};
use thiserror::Error;
use yf_domain::sha256;

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    System,
    User,
    Assistant,
}
#[derive(Clone, Serialize, Deserialize)]
pub struct Message {
    pub role: Role,
    pub content: String,
}

/// Field order is the v0.7 LLMRequest.model_dump_json wire order.
#[derive(Serialize, Deserialize)]
pub struct Request {
    pub model: String,
    pub messages: Vec<Message>,
    pub thinking: String,
    pub max_output_tokens: Option<u32>,
    pub temperature: Option<f64>,
    pub json_mode: bool,
    image: Option<()>,
}
impl Request {
    pub fn text(model: &str, messages: Vec<Message>) -> Self {
        Self {
            model: model.to_owned(),
            messages,
            thinking: "off".into(),
            max_output_tokens: None,
            temperature: None,
            json_mode: false,
            image: None,
        }
    }

    fn key(&self) -> Result<String, Error> {
        Ok(sha256(
            &serde_json::to_string(self).map_err(|_| Error::Invalid)?,
        ))
    }
}

pub use yf_domain::Usage;
#[derive(Serialize, Deserialize)]
pub struct Response {
    pub provider: String,
    pub model: String,
    pub text: String,
    pub usage: Usage,
    pub finish_reason: Option<String>,
    pub latency_ms: u64,
}
#[derive(Error, Debug)]
pub enum Error {
    #[error("invalid provider exchange")]
    Invalid,
    #[error("unrecorded or exhausted request")]
    Missing,
    #[error("unexpected provider or model")]
    Route,
    #[error("agent_not_found")]
    Unavailable,
    #[error("agent_disconnect")]
    Disconnected,
    #[error("llm_timeout")]
    Timeout,
    #[error("agent_cancelled")]
    Cancelled,
    #[error("agent_forbidden_tool")]
    Forbidden,
    #[error("agent_refused")]
    Refused,
    #[error("agent_quota")]
    Quota,
    #[error("agent_account")]
    Account,
    #[error("agent_no_model_call")]
    Notice,
    #[error("llm_truncated")]
    Truncated,
}
pub trait Provider {
    /// Metered refusals and truncated turns still consume subscription quota.
    fn failed_usage(&mut self) -> Usage {
        Usage::default()
    }

    fn complete(&mut self, request: &Request) -> Result<Response, Error>;
}

#[derive(Deserialize)]
struct Exchange {
    request: String,
    response: Response,
}
pub struct Replay {
    provider: String,
    replies: HashMap<String, VecDeque<Response>>,
}
impl Replay {
    pub fn read(provider: &str, stream: impl BufRead) -> Result<Self, Error> {
        let mut replies = HashMap::<String, VecDeque<_>>::new();
        for line in stream.lines() {
            let row: Exchange = serde_json::from_str(&line.map_err(|_| Error::Invalid)?)
                .map_err(|_| Error::Invalid)?;
            if row.response.provider != provider {
                return Err(Error::Route);
            }
            if provider == "echo" && row.response.usage.cost_usd.unwrap_or_default() != 0. {
                return Err(Error::Invalid);
            }
            replies
                .entry(row.request)
                .or_default()
                .push_back(row.response);
        }
        Ok(Self {
            provider: provider.to_string(),
            replies,
        })
    }
    pub fn exhausted(&self) -> bool {
        self.replies.values().all(VecDeque::is_empty)
    }
}
impl Provider for Replay {
    fn complete(&mut self, request: &Request) -> Result<Response, Error> {
        let queue = self
            .replies
            .get_mut(&request.key()?)
            .ok_or(Error::Missing)?;
        let next = queue.front().ok_or(Error::Missing)?;
        if next.provider != self.provider || next.model != request.model {
            return Err(Error::Route);
        }
        queue.pop_front().ok_or(Error::Missing)
    }
}

pub struct Echo;
impl Provider for Echo {
    fn complete(&mut self, request: &Request) -> Result<Response, Error> {
        if request.model != "echo" {
            return Err(Error::Route);
        }
        let chapter = &request.messages.get(1).ok_or(Error::Invalid)?.content;
        let ask = request
            .messages
            .last()
            .and_then(|m| m.content.lines().next())
            .ok_or(Error::Invalid)?;
        let lines: HashMap<_, _> = chapter
            .lines()
            .filter_map(|s| s.strip_prefix('[')?.split_once("] "))
            .collect();
        let mut answers = Vec::new();
        for word in ask.split_whitespace() {
            if let Some(n) = word.strip_prefix('[').and_then(|w| w.strip_suffix(']')) {
                let line = lines.get(n).ok_or(Error::Invalid)?;
                answers.push(format!("[{n}] {line}"));
            }
        }
        let text = if request
            .messages
            .first()
            .and_then(|m| m.content.lines().next())
            == Some("TASK: refine")
        {
            "OK".to_owned()
        } else {
            answers.join("\n")
        };
        let input = request
            .messages
            .iter()
            .map(|m| m.content.chars().count() as u64)
            .sum::<u64>()
            / 4;
        Ok(Response {
            provider: "echo".into(),
            model: "echo".into(),
            usage: Usage {
                input_tokens: input,
                cache_miss_tokens: input,
                output_tokens: text.chars().count() as u64 / 4,
                ..Usage::default()
            },
            text,
            finish_reason: Some("stop".into()),
            latency_ms: 0,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn echo_recording_cannot_be_used_to_charge_a_volume() {
        let req = Request::text("echo", vec![]);
        for price in [-0.5, 0.5] {
            let wire = serde_json::json!({"request":req.key().unwrap(),"response":{
                "provider":"echo","model":"echo","text":"reply","usage":{"cost_usd":price},"latency_ms":12
            }}).to_string();
            assert!(matches!(
                Replay::read("echo", wire.as_bytes()),
                Err(Error::Invalid)
            ));
        }
    }
    #[test]
    fn replay_python_wire_order_and_refuse_route_changes() {
        let raw = r#"{"model":"m","messages":[{"role":"user","content":"Một"}],"thinking":"off","max_output_tokens":null,"temperature":null,"json_mode":false,"image":null}"#;
        let request = Request::text(
            "m",
            vec![Message {
                role: Role::User,
                content: "Một".into(),
            }],
        );
        let wire = serde_json::json!({"request":sha256(raw),"response":{
            "provider":"mock","model":"m","text":"reply","usage":{"input_tokens":7},"latency_ms":12
        }})
        .to_string();
        assert!(matches!(
            Replay::read("agy", wire.as_bytes()),
            Err(Error::Route)
        ));
        let mut tape = Replay::read("mock", wire.as_bytes()).unwrap();
        assert!(matches!(
            tape.complete(&Request::text("m", vec![])),
            Err(Error::Missing)
        ));
        assert_eq!(tape.complete(&request).unwrap().usage.input_tokens, 7);
        assert!(tape.exhausted());
        assert!(matches!(tape.complete(&request), Err(Error::Missing)));
    }
}
