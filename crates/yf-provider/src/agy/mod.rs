//! Single-lane text-only AGY. Never select a default model, call tools or
//! convert a failed exchange into a request to another provider.
mod transport;
use super::{Error, Message, Provider, Request, Response, Role, Usage};
use regex::Regex;
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    process::Command,
    sync::{
        Arc, LazyLock,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use yf_domain::{nfc, sha256};

type Result<T> = std::result::Result<T, Error>;
pub const HELIUM_LOW: &str = "gemini-helium-low";
const HELIUM: &str = "gemini-helium";
const RULE: &str = "Trả lời trực tiếp trong tin nhắn này: không đọc, ghi file hay chạy lệnh; mọi dữ liệu cần thiết đã có ở trên.";

struct Deadline {
    until: Instant,
    cancel: Arc<AtomicBool>,
}
impl Deadline {
    fn remaining(&self) -> Result<Duration> {
        if self.cancel.load(Ordering::Acquire) {
            return Err(Error::Cancelled);
        }
        self.until
            .checked_duration_since(Instant::now())
            .ok_or(Error::Timeout)
    }
}

fn held(messages: &[Message]) -> String {
    static NOTES: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"⟦[^⟧]*⟧").unwrap());
    // Only a single model and effort can use this lane. Match v0.7's treatment
    // of rebuilt assistant turns; never normalize the user's words.
    let mut parts = Vec::new();
    for m in messages {
        let text = match m.role {
            Role::Assistant => nfc(&NOTES.replace_all(&m.content, ""))
                .chars()
                .filter(|c| c.is_alphanumeric())
                .collect(),
            _ => m.content.clone(),
        };
        parts.push((&m.role, text));
    }
    sha256(&serde_json::to_string(&parts).unwrap())
}

fn prompt(request: &Request, resumed: bool) -> Result<String> {
    let Some((ask, history)) = request.messages.split_last() else {
        return Err(Error::Invalid);
    };
    if !matches!(ask.role, Role::User) {
        return Err(Error::Invalid);
    }
    let mut parts = Vec::new();
    if resumed {
        parts.push(ask.content.clone());
    } else {
        let system = history
            .iter()
            .filter(|m| matches!(m.role, Role::System))
            .map(|m| m.content.as_str())
            .collect::<Vec<_>>()
            .join("\n\n");
        if !system.is_empty() {
            parts.push(format!("# Hướng dẫn\n{system}"));
        }
        let mut first = true;
        for m in history {
            let who = match m.role {
                Role::System => continue,
                Role::User => "Người dùng",
                Role::Assistant => "Bạn đã trả lời",
            };
            if first {
                parts.push(
                    "# Hội thoại trước đó (để hiểu ngữ cảnh; KHÔNG trả lời lại các lượt này)"
                        .into(),
                );
                first = false;
            }
            parts.push(format!("## {who}\n{}", m.content));
        }
        parts.push(format!("# Yêu cầu hiện tại\n{}", ask.content));
    }
    let mut rule =
        "Chỉ trả lời yêu cầu hiện tại, đúng định dạng đã quy định; không thêm lời dẫn.".to_owned();
    if request.json_mode {
        rule.push_str(" Chỉ trả về một đối tượng JSON hợp lệ.");
    }
    parts.extend([rule, RULE.into()]);
    Ok(parts.join("\n\n"))
}

fn classify(text: &str) -> Error {
    static QUOTA: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)usage limit|hit your|weekly limit|limit reached|quota|rate.?limit|too many requests|\b429\b|resets? (at|in|on)|try again (at|in)|out of (credits|usage)|credit balance").unwrap()
    });
    static AUTH: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)not logged in|log ?in|sign(ed)? ?(in|out)|authenticat|unauthori[sz]ed|\b401\b|\b403\b").unwrap()
    });
    if QUOTA.is_match(text) {
        Error::Quota
    } else if AUTH.is_match(text) {
        Error::Account
    } else {
        Error::Notice
    }
}

fn check(text: &str, usage: &Usage) -> Result<()> {
    static BLOCKED: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?im)^[\s⚠️]*agent executor error:.*\bblocked by content safety filters\b")
            .unwrap()
    });
    static ANSWER: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?im)^\W*\[\d+\]|^\s*(?:[{\[]|```)|\A\W*OK\W*\z").unwrap());
    if BLOCKED.is_match(text) {
        return Err(Error::Refused);
    }
    if text.trim().is_empty() {
        return Err(Error::Invalid);
    }
    if usage.input_tokens == 0 && usage.output_tokens == 0 && !ANSWER.is_match(text) {
        return Err(classify(text));
    }
    Ok(())
}

fn usage(raw: &Value) -> Result<Usage> {
    let count = |name: &str| {
        if raw[name].is_null() {
            Ok(0)
        } else {
            raw[name].as_u64().ok_or(Error::Invalid)
        }
    };
    let hit = count("cachedReadTokens")?;
    let miss = count("inputTokens")?;
    Ok(Usage {
        cache_hit_tokens: hit,
        cache_miss_tokens: miss,
        input_tokens: hit.checked_add(miss).ok_or(Error::Invalid)?,
        output_tokens: count("outputTokens")?,
        reasoning_tokens: count("thoughtTokens")?,
        ..Default::default()
    })
}

fn option<'a>(reply: &'a Value, name: &str) -> Result<Option<&'a Value>> {
    let mut found = None;
    for opt in reply["configOptions"].as_array().ok_or(Error::Route)? {
        if opt["category"].as_str().or_else(|| opt["id"].as_str()) == Some(name)
            && (opt["type"] != "select" || found.replace(opt).is_some())
        {
            return Err(Error::Route);
        }
    }
    Ok(found)
}
fn matches_helium(reply: &Value, configuring: bool) -> Result<bool> {
    let model = option(reply, "model")?.ok_or(Error::Route)?["currentValue"]
        .as_str()
        .ok_or(Error::Route)?;
    let level = option(reply, "thought_level")?;
    Ok(match level {
        Some(opt) => {
            (matches!(model, HELIUM | HELIUM_LOW) && opt["currentValue"] == "low")
                || (configuring && model == HELIUM && opt["currentValue"] == "high")
        }
        None => model == HELIUM_LOW,
    })
}

fn offers(opt: &Value, value: &str) -> bool {
    opt["options"].as_array().is_some_and(|list| {
        list.iter().any(|o| {
            o["value"] == value
                || o["options"]
                    .as_array()
                    .is_some_and(|group| group.iter().any(|item| item["value"] == value))
        })
    })
}

struct Lane {
    pipe: transport::Pipe,
    serial: u64,
    sessions: HashMap<String, String>,
    opened: usize,
}
impl Lane {
    fn start(command: Command, deadline: &Deadline) -> Result<Self> {
        let mut lane = Self {
            pipe: transport::Pipe::open(command)?,
            serial: 0,
            sessions: HashMap::new(),
            opened: 0,
        };
        let (hello,_) = lane.rpc("initialize", json!({
            "protocolVersion":1,"clientCapabilities":{"fs":{"readTextFile":false,"writeTextFile":false},"terminal":false},
            "clientInfo":{"name":"YomiFlow","version":env!("CARGO_PKG_VERSION")}
        }),deadline)?;
        if hello["protocolVersion"] != 1 {
            return Err(Error::Invalid);
        }
        Ok(lane)
    }

    fn rpc(&mut self, method: &str, params: Value, deadline: &Deadline) -> Result<(Value, String)> {
        self.serial += 1;
        deadline.remaining()?;
        self.pipe
            .send(&json!({"jsonrpc":"2.0","method":method,"params":params,"id":self.serial}))?;
        let mut text = String::new();
        let mut message = Value::Null;
        loop {
            let packet = self.pipe.next(deadline)?;
            if packet.get("method").is_some() {
                if method != "session/prompt"
                    || packet["params"]["sessionId"] != params["sessionId"]
                {
                    continue;
                }
                let update = &packet["params"]["update"];
                match update["sessionUpdate"].as_str() {
                    Some("agent_message_chunk") => {
                        if !update["messageId"].is_null() && update["messageId"] != message {
                            text.clear();
                        }
                        message = update["messageId"].clone();
                        if update["content"]["type"] != "text" {
                            return Err(Error::Invalid);
                        }
                        let chunk = update["content"]["text"].as_str().ok_or(Error::Invalid)?;
                        if text.len() + chunk.len() > transport::MAX_BYTES {
                            return Err(Error::Invalid);
                        }
                        text.push_str(chunk);
                    }
                    Some("tool_call") => text.clear(),
                    _ => {}
                }
                continue;
            }
            if packet["id"] != self.serial {
                return Err(Error::Invalid);
            }
            if let Some(err) = packet.get("error") {
                return Err(classify(&err.to_string()));
            }
            if !packet["result"].is_object() {
                return Err(Error::Invalid);
            }
            return Ok((packet["result"].clone(), text));
        }
    }
    fn select(
        &mut self,
        session: &str,
        opt: &Value,
        value: &str,
        deadline: &Deadline,
    ) -> Result<Value> {
        if !offers(opt, value) {
            return Err(Error::Route);
        }
        let id = opt["id"].as_str().ok_or(Error::Route)?;
        Ok(self
            .rpc(
                "session/set_config_option",
                json!({"sessionId":session,"configId":id,"value":value}),
                deadline,
            )?
            .0)
    }
    fn session(&mut self, deadline: &Deadline) -> Result<String> {
        let cwd = self.pipe.work.path().to_str().ok_or(Error::Invalid)?;
        let (init, _) = self.rpc("session/new", json!({"cwd":cwd,"mcpServers":[]}), deadline)?;
        let id = init["sessionId"]
            .as_str()
            .filter(|id| !id.is_empty())
            .ok_or(Error::Invalid)?;
        if self.sessions.values().any(|s| s == id) {
            return Err(Error::Invalid);
        }
        let models = option(&init, "model")?.ok_or(Error::Route)?;
        let model = if offers(models, HELIUM_LOW) {
            HELIUM_LOW
        } else {
            HELIUM
        };
        let mut reply = self.select(id, models, model, deadline)?;
        if let Some(levels) = option(&reply, "thought_level")? {
            reply = self.select(id, levels, "low", deadline)?;
            if option(&reply, "thought_level")?.ok_or(Error::Route)?["currentValue"] != "low" {
                return Err(Error::Route);
            }
        } else if model != HELIUM_LOW {
            return Err(Error::Route);
        }
        if option(&reply, "model")?.ok_or(Error::Route)?["currentValue"] != model {
            return Err(Error::Route);
        }
        self.opened += 1;
        Ok(id.to_owned())
    }
}

pub struct Agy {
    timeout: Duration,
    cancel: Arc<AtomicBool>,
    lane: Option<Lane>,
    rejected: Usage,
    #[cfg(test)]
    fake: Option<Command>,
}
impl Agy {
    pub fn new(timeout: Duration, cancel: Arc<AtomicBool>) -> Self {
        Self {
            timeout,
            cancel,
            lane: None,
            rejected: Usage::default(),
            #[cfg(test)]
            fake: None,
        }
    }
    #[cfg(test)]
    fn command(&mut self) -> Result<Command> {
        self.fake.take().ok_or(Error::Unavailable)
    }
    #[cfg(not(test))]
    fn command(&mut self) -> Result<Command> {
        let path = std::env::var_os("PATH").ok_or(Error::Unavailable)?;
        let binary = std::env::split_paths(&path)
            .filter(|dir| dir.is_absolute())
            .map(|dir| dir.join(if cfg!(windows) { "agy.exe" } else { "agy" }))
            .find(|file| file.is_file())
            .ok_or(Error::Unavailable)?;
        let mut cmd = Command::new(binary);
        cmd.arg("acp");
        Ok(cmd)
    }
}
impl Provider for Agy {
    fn failed_usage(&mut self) -> Usage {
        std::mem::take(&mut self.rejected)
    }
    fn complete(&mut self, request: &Request) -> Result<Response> {
        self.rejected = Usage::default();
        if request.model != HELIUM_LOW || !matches!(request.thinking.as_str(), "off" | "low") {
            return Err(Error::Route);
        }
        let Some((ask, history)) = request.messages.split_last() else {
            return Err(Error::Invalid);
        };
        if !matches!(ask.role, Role::User) {
            return Err(Error::Invalid);
        }
        let started = Instant::now();
        let deadline = Deadline {
            until: started.checked_add(self.timeout).ok_or(Error::Invalid)?,
            cancel: self.cancel.clone(),
        };
        deadline.remaining()?;
        // On any error drop the entire process. Its history is no longer known.
        let key = held(history);
        let mut lane = match self
            .lane
            .take()
            .filter(|l| l.opened < 8 || l.sessions.contains_key(&key))
        {
            Some(l) => l,
            None => Lane::start(self.command()?, &deadline)?,
        };
        let previous = lane.sessions.remove(&key);
        let query = prompt(request, previous.is_some())?;
        let session = match previous {
            Some(s) => s,
            None => lane.session(&deadline)?,
        };
        let (reply, text) = lane.rpc(
            "session/prompt",
            json!({"sessionId":session,"prompt":[{"type":"text","text":query}]}),
            &deadline,
        )?;
        self.rejected = usage(&reply["usage"])?;
        match reply["stopReason"].as_str() {
            Some("end_turn") => {}
            Some("refusal") => return Err(Error::Refused),
            Some("max_tokens" | "max_turn_requests") => return Err(Error::Truncated),
            Some("cancelled") => return Err(Error::Cancelled),
            _ => return Err(Error::Invalid),
        }
        check(&text, &self.rejected)?;
        let mut turns = request.messages.clone();
        turns.push(Message {
            role: Role::Assistant,
            content: text.clone(),
        });
        lane.sessions.insert(held(&turns), session);
        deadline.remaining()?;
        self.lane = Some(lane);
        Ok(Response {
            provider: "agy".into(),
            model: HELIUM_LOW.into(),
            text,
            usage: std::mem::take(&mut self.rejected),
            finish_reason: Some("stop".into()),
            latency_ms: started.elapsed().as_millis() as u64,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{path::Path, thread};
    fn agent(behavior: &str, marks: &Path) -> Agy {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let mut command = Command::new(root.join(if cfg!(windows) {
            ".venv/Scripts/python.exe"
        } else {
            ".venv/bin/python"
        }));
        command
            .args(["-I", "-X", "utf8"])
            .arg(root.join("tests/support/fake_acp_agent.py"))
            .arg(behavior)
            .arg(marks);
        if behavior != "unsupported" {
            command.arg("--helium");
        }
        let mut agent = Agy::new(Duration::from_secs(15), Default::default());
        agent.fake = Some(command);
        agent
    }
    fn message(role: Role, text: &str) -> Message {
        Message {
            role,
            content: text.into(),
        }
    }
    fn request() -> Request {
        Request::text(
            HELIUM_LOW,
            vec![
                message(Role::System, "Quy tắc"),
                message(Role::User, "Dịch"),
            ],
        )
    }

    #[test]
    fn select_only_confirmed_helium_and_strip_environment() {
        let dir = tempfile::tempdir().unwrap();
        for (mode, model) in [("combined", HELIUM_LOW), ("echo", HELIUM)] {
            let mut agy = agent(mode, dir.path());
            agy.fake.as_mut().unwrap().env("DUMMY_API_KEY", "test");
            let mut r = request();
            r.json_mode = true;
            let response = agy.complete(&r).unwrap();
            let info: Value = serde_json::from_str(&response.text).unwrap();
            assert_eq!(info["env"], json!([]));
            assert_eq!(info["model"], model);
            if mode == "echo" {
                assert_eq!(info["thought_level"], "low");
            }
            assert_eq!(
                info["prompt"],
                format!(
                    "# Hướng dẫn\nQuy tắc\n\n# Yêu cầu hiện tại\nDịch\n\nChỉ trả lời yêu cầu hiện tại, đúng định dạng đã quy định; không thêm lời dẫn. Chỉ trả về một đối tượng JSON hợp lệ.\n\n{RULE}"
                )
            );
            drop(agy);
            assert!(!Path::new(info["cwd"].as_str().unwrap()).exists());
        }
        for mode in ["unsupported", "ignored"] {
            let mut agy = agent(mode, dir.path());
            assert!(matches!(agy.complete(&request()), Err(Error::Route)));
            assert!(agy.lane.is_none());
        }
    }
    #[test]
    fn accept_setup_notifications_but_reject_drift_during_a_prompt() {
        let dir = tempfile::tempdir().unwrap();
        assert!(matches!(
            agent("other-model", dir.path()).complete(&request()),
            Err(Error::Route)
        ));
        let response = agent("notify", dir.path()).complete(&request()).unwrap();
        assert_eq!(response.text, "[1] Xin chào");
        assert!(matches!(
            agent("drift", dir.path()).complete(&request()),
            Err(Error::Route)
        ));
    }
    #[test]
    fn match_only_a_real_history_and_ignore_other_sessions() {
        let dir = tempfile::tempdir().unwrap();
        let mut agy = agent("talk", dir.path());
        let mut r = request();
        let answer = agy.complete(&r).unwrap();
        r.messages.extend([
            message(Role::Assistant, &format!("{} ⟦note⟧", answer.text)),
            message(Role::User, "Tiếp"),
        ]);
        let answer = agy.complete(&r).unwrap();
        r.messages.extend([
            message(Role::Assistant, &answer.text),
            message(Role::User, "Nữa"),
        ]);
        r.messages[2].content.push_str("sửa");
        agy.complete(&r).unwrap();
        let prompts = std::fs::read_to_string(dir.path().join("prompts.jsonl")).unwrap();
        let records: Vec<Value> = prompts
            .lines()
            .map(|s| serde_json::from_str(s).unwrap())
            .collect();
        assert_eq!(records.len(), 3);
        assert_eq!(records[0][1], records[1][1]);
        assert!(
            records[1][2]
                .as_str()
                .unwrap()
                .starts_with("Tiếp\n\nChỉ trả lời")
        );
        assert_ne!(records[1][1], records[2][1]);
        assert!(records[2][2].as_str().unwrap().contains("sửa"));
        let mut agy = agent("late-words", dir.path());
        agy.complete(&request()).unwrap();
        assert_eq!(agy.complete(&request()).unwrap().text, "[1] Lượt 2");
    }
    #[test]
    fn keep_last_message_and_distinguish_cache_from_quota() {
        let dir = tempfile::tempdir().unwrap();
        let reply = agent("ok", dir.path()).complete(&request()).unwrap();
        assert_eq!(reply.text, "[1] Xin chào");
        let u = reply.usage;
        assert_eq!(
            (
                u.input_tokens,
                u.cache_hit_tokens,
                u.cache_miss_tokens,
                u.output_tokens,
                u.reasoning_tokens,
                u.cost_usd
            ),
            (150, 50, 100, 20, 5, None)
        );
        for b in ["unmetered-answer", "quotes-filter"] {
            agent(b, dir.path()).complete(&request()).unwrap();
        }
    }
    #[test]
    fn fail_closed_without_echoing_agent_errors() {
        let dir = tempfile::tempdir().unwrap();
        for (b, error) in [
            ("permission", Error::Forbidden),
            ("child", Error::Forbidden),
            ("execute", Error::Forbidden),
            ("blocked-midway", Error::Refused),
            ("refusal", Error::Refused),
            ("notice-quota", Error::Quota),
            ("quota", Error::Quota),
            ("notice", Error::Notice),
            ("crash", Error::Disconnected),
        ] {
            let mut agy = agent(b, dir.path());
            let err = agy.complete(&request()).err().unwrap();
            assert_eq!(err.to_string(), error.to_string(), "{b}");
            assert!(agy.lane.is_none());
            assert!(!dir.path().join("was-allowed").exists());
        }
    }
    #[test]
    fn idle_chunks_cannot_enter_a_resumed_answer() {
        let dir = tempfile::tempdir().unwrap();
        let mut agy = agent("idle-words", dir.path());
        let mut r = request();
        let answer = agy.complete(&r).unwrap();
        r.messages.extend([
            message(Role::Assistant, &answer.text),
            message(Role::User, "Tiếp"),
        ]);
        thread::sleep(Duration::from_millis(800));
        assert_eq!(agy.complete(&r).unwrap().text, "[1] Xin chào");
    }
    #[test]
    fn idle_notifications_cannot_block_the_monitor() {
        let dir = tempfile::tempdir().unwrap();
        let mut agy = agent("idle-tool", dir.path());
        agy.complete(&request()).unwrap();
        thread::sleep(Duration::from_millis(900));
        assert!(agy.lane.as_ref().unwrap().pipe.stopped());
    }
    #[test]
    fn timeout_cancel_and_late_violation_close_the_process() {
        let dir = tempfile::tempdir().unwrap();
        let mut agy = agent("hang", dir.path());
        agy.timeout = Duration::from_millis(250);
        assert!(matches!(agy.complete(&request()), Err(Error::Timeout)));
        let mut agy = agent("hang", dir.path());
        let stop = agy.cancel.clone();
        thread::spawn(move || {
            thread::sleep(Duration::from_millis(300));
            stop.store(true, Ordering::Release);
        });
        assert!(matches!(agy.complete(&request()), Err(Error::Cancelled)));
        let mut agy = agent("late-tool", dir.path());
        agy.complete(&request()).unwrap();
        thread::sleep(Duration::from_millis(900));
        assert!(matches!(
            agy.complete(&request()),
            Err(Error::Forbidden | Error::Disconnected)
        ));
    }
}
