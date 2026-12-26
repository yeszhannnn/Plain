//! Browser-only console target. Real checked Core in, a capability-free Wasm module out.
use crate::core::{Ex, St, E, S};
use crate::syntax::{EngError, Res};
use crate::types::{Ty, Types};
use serde_json::{json, Value};
use std::collections::HashMap;

const FILE: &str = "program.eng";
const MAX_SOURCE: usize = 8 * 1024;
const MAX_STDIN: usize = 8 * 1024;
const MAX_STDIN_LINES: usize = 256;
const MAX_VIRTUAL_NAME: usize = 64;
const MAX_VIRTUAL_TEXT: usize = 8192;
const MAX_CONSOLE_OUTPUT: usize = 64 * 1024;

fn problem(line: u32, message: &str) -> EngError {
    EngError::new(message, line, FILE)
}

fn action(source: &str, mode: u32) -> Res<Value> {
    action_with_input(source, mode, "")
}
fn action_with_input(source: &str, mode: u32, stdin: &str) -> Res<Value> {
    action_with_resources(source, mode, stdin, None)
}

// A single neutral ASCII basename, never a platform path. Case-sensitive
// comparison is simply against the supplied name; no filesystem is consulted.
fn neutral_name(name: &str) -> bool {
    !name.is_empty() && name.len() <= MAX_VIRTUAL_NAME
        && name.as_bytes()[0].is_ascii_alphanumeric()
        && name.split('.').all(|part| !part.is_empty() && part.bytes().all(|b|
            b.is_ascii_alphanumeric() || matches!(b,b'-'|b'_')))
        && !{
            let stem = name.split('.').next().unwrap_or("").to_ascii_uppercase();
            matches!(stem.as_str(),"CON"|"PRN"|"AUX"|"NUL") ||
                (stem.len()==4 && (stem.starts_with("COM") || stem.starts_with("LPT"))
                && matches!(stem.as_bytes()[3], b'0'..=b'9'))
        }
}
#[derive(Clone,Copy)]
struct VirtualFile<'a> { name: &'a str, text: &'a str }
impl<'a> VirtualFile<'a> {
    fn checked(name: &'a str, text: &'a str) -> Res<Self> {
        if !name.is_empty() && !neutral_name(name) {
            return Err(problem(0, "A virtual filename must be a neutral ASCII basename, at most 64 bytes, without paths."));
        }
        if text.len()>MAX_VIRTUAL_TEXT || text.contains('\0') || name.is_empty()&&!text.is_empty() {
            return Err(problem(0, "Virtual file text is limited to 8192 UTF-8 bytes, without NUL; an empty namespace has no text."));
        }
        Ok(Self{name,text})
    }
}
fn action_with_resources(source: &str, mode: u32, stdin: &str, virtual_file: Option<VirtualFile<'_>>) -> Res<Value> {
    if stdin.len() > MAX_STDIN || stdin.split_inclusive('\n').count() > MAX_STDIN_LINES {
        return Err(problem(0, "Offline prewritten input accepts at most 8192 UTF-8 bytes and 256 lines."));
    }
    if stdin.contains('\0') || stdin.split_inclusive('\n').any(|line| {
        let line = line.strip_suffix('\n').unwrap_or(line);
        line.strip_suffix('\r').unwrap_or(line).contains('\r')
    }) {
        return Err(problem(0, "Offline input requires text lines, without NUL or embedded carriage returns."));
    }
    if source.len() > MAX_SOURCE {
        return Err(problem(0, "The offline editor accepts at most 8192 UTF-8 bytes."));
    }
    // Match the parser's physical sentence boundaries, not lines or raw substrings.
    for sentence in crate::syntax::split_sentences(source, FILE)? {
        if crate::parser::starts_with_word(&sentence.text, &["use"]) {
            return Err(problem(sentence.line, "Offline programs cannot use other files or packages."));
        }
    }
    let p = crate::compile_source(source, FILE)?;
    match mode {
        0 => Ok(json!({"ok": true})),
        1 => Ok(json!({"ok": true, "explain": crate::explain::explain(&p.prog, &p.types, FILE)})),
        2 => {
            let mut emit = Emitter { types: &p.types, code: vec![], texts: vec![],
                vars: HashMap::new(), locals: 0 };
            if let Err(err)=emit.body(&p.prog) {
                return interpret(&p.prog, &p.types, stdin, virtual_file).map_err(|line| {
                    if line == 0 { err } else { Emitter::unsupported(line) }
                });
            }
            let wasm = emit.finish();
            Ok(json!({"ok": true, "wasm": wasm, "texts": emit.texts}))
        }
        _ => Err(problem(0, "Unknown offline compiler action.")),
    }
}

fn uint(out: &mut Vec<u8>, mut n: usize) {
    while n >= 128 {
        out.push((n as u8 & 127) | 128);
        n >>= 7;
    }
    out.push(n as u8);
}

fn signed(out: &mut Vec<u8>, mut n: i64) {
    loop {
        let b = (n as u8) & 127;
        n >>= 7;
        if (n == 0 && b & 64 == 0) || (n == -1 && b & 64 != 0) {
            out.push(b);
            break;
        }
        out.push(b | 128);
    }
}

fn section(out: &mut Vec<u8>, kind: u8, data: &[u8]) {
    out.push(kind);
    uint(out, data.len());
    out.extend_from_slice(data);
}

struct Emitter<'a> {
    types: &'a Types,
    code: Vec<u8>,
    texts: Vec<String>,
    vars: HashMap<String, usize>,
    locals: usize, // All locals are signed 64-bit; booleans exist only on the stack.
}

impl Emitter<'_> {
    fn local(&mut self) -> usize {
        let old = self.locals;
        self.locals += 1;
        old
    }

    fn op(&mut self, opcode: u8, index: usize) {
        self.code.push(opcode);
        uint(&mut self.code, index);
    }

    fn int(&mut self, value: i64) {
        self.code.push(0x42);
        signed(&mut self.code, value);
    }

    fn name(&self, e: &E, name: &str) -> bool {
        matches!(self.types.of(e), Ty::C(t) if t.name == name)
    }

    fn unsupported(line: u32) -> EngError {
        problem(line, "The offline Run target supports only a subset of whole-number, list, and function programs. No files, network, foreign code or live input.")
    }

    fn integer(&mut self, e: &E, line: u32) -> Res<()> {
        if !self.name(e, "Int") {
            return Err(Self::unsupported(line));
        }
        match &e.k {
            Ex::Num(n) => self.int(*n),
            Ex::Var(v) if v.scope == "global" => {
                let id = *self.vars.get(&v.name).ok_or_else(|| Self::unsupported(line))?;
                self.op(0x20, id);
            }
            Ex::Bin(op, l, r) if matches!(op.as_str(), "/" | "%") => {
                // Native signed division truncates toward zero and wraps MIN / -1.
                // Wasm i64.div_s would trap for that input; explicitly preserve native behavior.
                let a = self.local();
                let b = self.local();
                self.integer(l, line)?;
                self.op(0x21, a);
                self.integer(r, line)?;
                self.op(0x22, b);
                self.code.extend_from_slice(&[0x50, 0x04, 0x40, 0x41]);
                signed(&mut self.code, -i64::from(line)); // Negative text indices carry the authored arithmetic-error line.
                self.op(0x10, 1);
                self.code.push(0x0b);
                self.op(0x20, b);
                self.int(-1);
                self.code.extend_from_slice(&[0x51, 0x04, 0x7e]);
                self.int(0);
                if op == "/" {
                    self.op(0x20, a);
                    self.code.push(0x7d);
                }
                self.code.push(0x05);
                self.op(0x20, a);
                self.op(0x20, b);
                self.code.push(if op == "/" { 0x7f } else { 0x81 });
                self.code.push(0x0b);
            }
            Ex::Bin(op, l, r) => {
                let ins = match op.as_str() {
                    "+" => 0x7c, "-" => 0x7d, "*" => 0x7e,
                    _ => return Err(Self::unsupported(line)),
                };
                self.integer(l, line)?;
                self.integer(r, line)?;
                self.code.push(ins);
            }
            _ => return Err(Self::unsupported(line)),
        }
        Ok(())
    }

    fn condition(&mut self, e: &E, line: u32) -> Res<()> {
        match &e.k {
            Ex::Truth | Ex::BoolLit(true) => self.code.extend_from_slice(&[0x41, 1]),
            Ex::BoolLit(false) => self.code.extend_from_slice(&[0x41, 0]),
            Ex::Logic(op, args) if op == "not" && args.len() == 1 => {
                self.condition(&args[0], line)?;
                self.code.push(0x45);
            }
            Ex::Logic(op, args) if matches!(op.as_str(), "and" | "or") && !args.is_empty() => {
                self.condition(&args[0], line)?;
                for arg in &args[1..] {
                    self.code.extend_from_slice(&[0x04, 0x7f]);
                    if op == "and" {
                        self.condition(arg, line)?;
                        self.code.extend_from_slice(&[0x05, 0x41, 0]);
                    } else {
                        self.code.extend_from_slice(&[0x41, 1, 0x05]);
                        self.condition(arg, line)?;
                    }
                    self.code.push(0x0b);
                }
            }
            Ex::Cmp { op, left, right, .. } => {
                let ins = match op.as_str() {
                    "==" => 0x51, "!=" => 0x52, "<" => 0x53,
                    ">" => 0x55, "<=" => 0x57, ">=" => 0x59,
                    _ => return Err(Self::unsupported(line)),
                };
                self.integer(left, line)?;
                self.integer(right, line)?;
                self.code.push(ins);
            }
            _ => return Err(Self::unsupported(line)),
        }
        Ok(())
    }

    fn body(&mut self, body: &[S]) -> Res<()> {
        for s in body {
            let line = s.line;
            match &s.k {
                St::Assign { target, expr } => {
                    let Ex::Var(v) = &target.k else { return Err(Self::unsupported(line)); };
                    if v.scope != "global" || !self.name(target, "Int") {
                        return Err(Self::unsupported(line));
                    }
                    self.integer(expr, line)?;
                    let id = if let Some(&id) = self.vars.get(&v.name) { id } else {
                        let id = self.local();
                        self.vars.insert(v.name.clone(), id);
                        id
                    };
                    self.op(0x21, id);
                }
                St::Print(parts) => {
                    for part in parts {
                        if let Ex::Text(text) = &part.k {
                            // Native console prints C strings.
                            let text = text.split('\0').next().unwrap_or_default();
                            let id = self.texts.len();
                            self.code.push(0x41);
                            signed(&mut self.code, id as i64);
                            self.texts.push(text.to_owned());
                            self.op(0x10, 1);
                        } else {
                            self.integer(part, line)?;
                            self.op(0x10, 0);
                        }
                    }
                    self.op(0x10, 2);
                }
                St::If { cond, then, else_ } => {
                    self.condition(cond, line)?;
                    self.code.extend_from_slice(&[0x04, 0x40]);
                    let before = self.vars.clone();
                    self.body(&then.borrow())?;
                    self.vars.clone_from(&before);
                    if let Some(other) = &*else_.borrow() {
                        self.code.push(0x05);
                        self.body(other)?;
                        self.vars.clone_from(&before);
                    }
                    self.code.push(0x0b);
                }
                St::While { cond, body } => {
                    self.code.extend_from_slice(&[0x02, 0x40, 0x03, 0x40]);
                    self.condition(cond, line)?;
                    self.code.extend_from_slice(&[0x45, 0x0d, 1]);
                    let before = self.vars.clone();
                    self.body(&body.borrow())?;
                    self.vars = before;
                    self.code.extend_from_slice(&[0x0c, 0, 0x0b, 0x0b]);
                }
                St::Repeat { count, body } => {
                    let left = self.local();
                    self.integer(count, line)?;
                    self.op(0x21, left);
                    self.code.extend_from_slice(&[0x02, 0x40, 0x03, 0x40]);
                    self.op(0x20, left);
                    self.int(0);
                    self.code.extend_from_slice(&[0x57, 0x0d, 1]);
                    let before = self.vars.clone();
                    self.body(&body.borrow())?;
                    self.vars = before;
                    self.op(0x20, left);
                    self.int(1);
                    self.code.push(0x7d);
                    self.op(0x21, left);
                    self.code.extend_from_slice(&[0x0c, 0, 0x0b, 0x0b]);
                }
                _ => return Err(Self::unsupported(line)),
            }
        }
        Ok(())
    }

    fn finish(&mut self) -> Vec<u8> {
        let mut module = b"\0asm\x01\0\0\0".to_vec();
        section(&mut module, 1, &[3, 0x60, 1, 0x7e, 0, 0x60, 1, 0x7f, 0, 0x60, 0, 0]);
        let mut imports = vec![3];
        for (index, name) in [b"number".as_slice(), b"text", b"line"].into_iter().enumerate() {
            imports.extend_from_slice(&[4, b'h', b'o', b's', b't', name.len() as u8]);
            imports.extend_from_slice(name);
            imports.extend_from_slice(&[0, index as u8]); // Function and its signature.
        }
        section(&mut module, 2, &imports);
        section(&mut module, 3, &[1, 2]); // One () -> () function.
        section(&mut module, 7, &[1, 3, b'r', b'u', b'n', 0, 3]);
        let mut body = vec![1];
        uint(&mut body, self.locals);
        body.push(0x7e);
        body.append(&mut self.code);
        body.push(0x0b);
        let mut code = vec![1];
        uint(&mut code, body.len());
        code.append(&mut body);
        section(&mut module, 10, &code);
        module
    }
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
mod interface {
    use super::*;
    use std::cell::RefCell;

    thread_local! {
        static INPUT: RefCell<[u8; MAX_SOURCE]> = const { RefCell::new([0; MAX_SOURCE]) };
        static STDIN: RefCell<[u8; MAX_STDIN]> = const { RefCell::new([0; MAX_STDIN]) };
        static VIRTUAL_NAME: RefCell<[u8; MAX_VIRTUAL_NAME]> = const { RefCell::new([0; MAX_VIRTUAL_NAME]) };
        static VIRTUAL_TEXT: RefCell<[u8; MAX_VIRTUAL_TEXT]> = const { RefCell::new([0; MAX_VIRTUAL_TEXT]) };
        static OUTPUT: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_input() -> *mut u8 {
        INPUT.with(|p| p.borrow_mut().as_mut_ptr())
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_stdin() -> *mut u8 {
        STDIN.with(|p| p.borrow_mut().as_mut_ptr())
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_virtual_name() -> *mut u8 {
        VIRTUAL_NAME.with(|p| p.borrow_mut().as_mut_ptr())
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_virtual_text() -> *mut u8 {
        VIRTUAL_TEXT.with(|p| p.borrow_mut().as_mut_ptr())
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_request(size: usize, mode: u32) -> usize {
        plain_browser_request_with_input(size, mode, 0)
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_request_with_input(size: usize, mode: u32, input_size: usize) -> usize {
        plain_browser_request_with_resources(size, mode, input_size, 0, 0, 0)
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_request_with_resources(size: usize, mode: u32, input_size: usize,
        virtual_enabled: u32, name_size: usize, text_size: usize) -> usize {
        let result = INPUT.with(|p| {
            let p = p.borrow();
            let source = p.get(..size).and_then(|b| std::str::from_utf8(b).ok())
                .ok_or_else(|| problem(0, "Invalid or oversized UTF-8 program."))?;
            STDIN.with(|input| {
                let input = input.borrow();
                let stdin = input.get(..input_size).and_then(|b| std::str::from_utf8(b).ok())
                    .ok_or_else(|| problem(0, "Invalid or oversized UTF-8 input."))?;
                VIRTUAL_NAME.with(|name| VIRTUAL_TEXT.with(|text| {
                    let name=name.borrow();
                    let text=text.borrow();
                    let virtual_file = match (virtual_enabled, name_size, text_size) {
                        (0,0,0) => None,
                        (1,_,_) if mode==2 => {
                            let name = name.get(..name_size).and_then(|b| std::str::from_utf8(b).ok())
                                .ok_or_else(|| problem(0, "Invalid or oversized UTF-8 virtual filename."))?;
                            let text = text.get(..text_size).and_then(|b| std::str::from_utf8(b).ok())
                                .ok_or_else(|| problem(0, "Invalid or oversized UTF-8 virtual file text."))?;
                            Some(VirtualFile::checked(name,text)?)
                        }
                        _ => return Err(problem(0, "Virtual input requires an explicit enabled Run.")),
                    };
                    action_with_resources(source, mode, stdin, virtual_file)
                }))
            })
        });
        // All explicit user data is consumed by one request only.
        STDIN.with(|p| p.borrow_mut().fill(0));
        VIRTUAL_NAME.with(|p| p.borrow_mut().fill(0));
        VIRTUAL_TEXT.with(|p| p.borrow_mut().fill(0));
        let result = result.unwrap_or_else(|error| {
            json!({"ok": false, "line": error.line, "message": error.message})
        });
        OUTPUT.with(|p| {
            let bytes = serde_json::to_vec(&result).expect("JSON values serialize");
            let size = bytes.len();
            *p.borrow_mut() = bytes;
            size
        })
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_output() -> *const u8 {
        OUTPUT.with(|p| p.borrow().as_ptr())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn optional_contact_fields() {
        let source = include_str!("../../tests/offline_optional.eng");
        let expected = "Ana: 555 0100, nothing\n  next year: 1\nBob: nothing, 41\n  no phone, write a letter instead\n  next year: 42\n";
        assert_eq!(action(source, 2).unwrap()["console"], expected);
        let edited = source.replace("age 41", "age 0");
        let expected = expected.replace("nothing, 41", "nothing, 0").replace("next year: 42", "next year: 1");
        assert_eq!(action(&edited, 2).unwrap()["console"], expected);
    }

    #[test]
    fn authored_frontend_and_target() {
        let source = "set total to 3.\nrepeat 2 times:\n  set total to total plus 4.\nsay \"Total: \" and then total.\n";
        assert_eq!(action(source, 0).unwrap()["ok"], true);
        assert!(action(source, 1).unwrap()["explain"].as_str().unwrap().contains("total"));
        let artifact = action(source, 2).unwrap();
        assert_eq!(artifact["wasm"][0], 0);
        assert_eq!(artifact["texts"][0], "Total: ");
        assert!(action("say \"valid\". use \"outside.eng\".", 0).unwrap_err().message.contains("cannot use"));
        assert!(action("write \"bad\" to file \"target\".", 2).is_err());
    }
}

// The fallback executes checked Core inside the same import-free, memory-capped
// Wasm instance. No source-to-JS bridge, ambient I/O, or calls to host libraries.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Currency {
    Dollars,
    Euros,
    Yen,
}

impl Currency {
    fn unit(self) -> &'static str {
        match self {
            Self::Dollars => "dollars",
            Self::Euros => "euros",
            Self::Yen => "yen",
        }
    }

    fn scale(self) -> i64 {
        if self == Self::Yen { 1 } else { 100 }
    }
}

type Frame = HashMap<String,Datum>;
#[derive(Clone)]
enum Datum {
    Nothing, Money(i64, Currency), MoneyPart(i64, i64, Currency),
    JsonBool(bool), JsonDecimal(f64), Ratio(i64, i64), Decimal(f64), Int(i64), Text(String), List(std::rc::Rc<std::cell::RefCell<Vec<Datum>>>), Record(crate::core::Kind, Frame), Closure(E,Frame),
}
use Datum::*;
fn key(e:&E)->Option<String>{
    if let Ex::Var(v)=&e.k {Some(v.name.clone())} else {None}
}
fn number(d:Datum)->Option<i64>{if let Int(n)=d {Some(n)}else{None}}
fn condition(d: Datum) -> Option<bool> {
    match d {
        JsonBool(value) => Some(value),
        Int(value) => Some(value != 0),
        _ => None,
    }
}
fn list(d:Datum)->Option<Vec<Datum>>{if let List(l)=d{Some(l.borrow().clone())}else{None}}
fn new_list(items: Vec<Datum>) -> Datum { List(std::rc::Rc::new(std::cell::RefCell::new(items))) }
// Safe key expressions: no command/function invocation or list mutation.
fn preview_order_key(e: &E) -> bool {
    match &e.k {
        Ex::Var(_) | Ex::Num(_) | Ex::Dec(_) | Ex::Text(_) => true,
        Ex::Field { obj, .. } => preview_order_key(obj),
        Ex::Builtin(name, args) if name == "length" && args.len() == 1 => preview_order_key(&args[0]),
        _ => false,
    }
}
fn scalar_order(a: &Datum, b: &Datum) -> Option<std::cmp::Ordering> {
    match (a, b) {
        (Int(x), Int(y)) => Some(x.cmp(y)),
        (Decimal(x), Decimal(y)) if x.is_finite() && y.is_finite() => x.partial_cmp(y),
        _ => None,
    }
}
fn safe_decimal_text(n: f64) -> Option<String> {
    // Restrict to ordinary fixed notation and at most 12 significant digits,
    // where Python and C's 12g formatting agree with shortest-roundtrip text.
    if !n.is_finite() || n.abs() >= 1e6 || (n != 0. && n.abs() < 1e-4) { return None; }
    let text = crate::pyfmt::float_repr(n);
    let digits: String = text.chars().filter(char::is_ascii_digit).collect();
    (digits.trim_start_matches('0').trim_end_matches('0').len() <= 12).then_some(text)
}
fn ratio_parts(d: Datum) -> Option<(i128, i128)> {
    match d {
        Ratio(n, d) => Some((n.into(), d.into())),
        Int(n) if n != i64::MIN => Some((n.into(), 1)),
        _ => None,
    }
}

fn exact_text(n: i64, d: i64) -> String {
    let mut prime = d;
    for factor in [2, 5] {
        while prime % factor == 0 {
            prime /= factor;
        }
    }
    if prime != 1 {
        return format!("{n}/{d}");
    }
    let sign = if n < 0 { "-" } else { "" };
    let n = i128::from(n).abs();
    let d = i128::from(d);
    let mut text = format!("{sign}{}", n / d);
    let mut rem = n % d;
    if rem != 0 {
        text.push('.');
    }
    while rem != 0 {
        let digit = rem * 10;
        text.push((b'0' + (digit / d) as u8) as char);
        rem = digit % d;
    }
    text
}

fn away(n: i128, d: i128) -> i128 {
    n / d + if (n % d).abs() * 2 >= d { n.signum() } else { 0 }
}

fn show(d:Datum)->Option<String>{
    Some(match d{
        Money(n, currency) => {
            let unit = currency.unit();
            if currency.scale() == 1 {
                format!("{n} {unit}")
            } else {
                let sign = if n < 0 { "-" } else { "" };
                let magnitude = n.unsigned_abs();
                format!("{sign}{}.{:02} {unit}", magnitude / 100, magnitude % 100)
            }
        }
        MoneyPart(..) => return None,
        Nothing => "nothing".into(),
        Ratio(n, d) => exact_text(n, d),
        Decimal(n) => safe_decimal_text(n)?,
        JsonBool(v)=>v.to_string(),JsonDecimal(v)=>format!("{v:.1}"),Int(n)=>n.to_string(),Text(t)=>t,Closure(..)=>"function".into(),
        Record(kind, fields) if kind.members.is_empty() => {
            let mut parts = Vec::new();
            for field in &kind.fields {
                let value = fields.get(field)?.clone();
                if !matches!(value, Int(_) | Text(_) | Nothing)
                    || matches!(&value, Text(t) if t.contains('\0')) { return None; }
                parts.push(format!("{}: {}", kind.field_display.get(field)?, show(value)?));
            }
            format!("{} ({})", kind.name, parts.join(", "))
        }
        Record(..)=>return None,
        List(l)=>{
            let l = l.borrow().clone();
            if l.is_empty(){return Some("nothing".into())}
            let mut s=String::new();
            let n=l.len();
            for(i,item) in l.into_iter().enumerate(){
                if i>0{s.push_str(if i+1==n{" and "}else{", "})}
                s.push_str(&show(item)?);
            }
            s
        }
    })
}
// The offline subset reads complete JSON documents but never reserializes a
// selected fragment. Keep both scan work and recursion bounded before parsing.
fn json_ws(s: &str) -> &str {
    s.trim_start_matches([' ', '\r', '\n', '\t'])
}

fn json_token<'a, T: serde_core::Deserialize<'a>>(s: &'a str) -> Option<(T, &'a str)> {
    let mut tokens = serde_json::Deserializer::from_str(s).into_iter::<T>();
    let value = tokens.next()?.ok()?;
    Some((value, json_ws(s.get(tokens.byte_offset()..)?)))
}

fn json_raw(s: &str) -> Option<(&str, &str)> {
    let (value, rest) = json_token::<&serde_json::value::RawValue>(s)?;
    Some((value.get(), rest))
}

fn json_member(s: &str) -> Option<(String, &str, &str)> {
    let (key, rest) = json_token::<String>(s)?;
    let (value, rest) = json_raw(json_ws(rest.strip_prefix(':')?))?;
    Some((key, value, rest))
}

// Restrict record conversion to flat, unique-key JSON objects and scalar fields.
// The shared Python/native subset does not promise duplicate-key or coercion parity.
fn simple_json_type(ty: &Ty) -> Option<(&str, bool)> {
    if let Ty::C(con) = ty {
        if matches!(con.name.as_str(), "Int" | "Text") { return Some((&con.name, false)); }
        if con.name == "Maybe" {
            if let Some(Ty::C(inner)) = con.args.first() {
                if matches!(inner.name.as_str(), "Int" | "Text") {
                    return Some((&inner.name, true));
                }
            }
        }
    }
    None
}

fn simple_json_object(raw: &str) -> Option<HashMap<String, &str>> {
    if raw.len() > 4096 { return None; }
    let (fragment, rest) = json_raw(json_ws(raw))?;
    if !rest.is_empty() { return None; }
    let mut tail = json_ws(fragment.strip_prefix('{')?);
    let mut fields = HashMap::new();
    while tail != "}" {
        let (key, val, rest) = json_member(tail)?;
        if key.contains('\0') || val.starts_with(['{', '[']) { return None; }
        if val.starts_with('"') {
            let text: String = serde_json::from_str(val).ok()?;
            if text.contains('\0') { return None; }
        }
        if fields.insert(key, val).is_some() || fields.len() > 64 { return None; }
        tail = if rest == "}" { rest } else { json_ws(rest.strip_prefix(',')?) };
    }
    Some(fields)
}

// The caller validates the entire document first, so an absent segment is
// distinct from a malformed document or a denied browser capability.
fn json_path_segment<'a>(fragment: &'a str, part: &str) -> Option<&'a str> {
    if let Some(array) = fragment.strip_prefix('[') {
        if part.is_empty() || part.len() > 9 || !part.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        let index = part.parse::<usize>().ok()?.checked_sub(1)?;
        let mut tail = json_ws(array);
        for _ in 0..index {
            tail = json_ws(json_raw(tail)?.1.strip_prefix(',')?);
        }
        Some(json_raw(tail)?.0)
    } else {
        let mut tail = json_ws(fragment.strip_prefix('{')?);
        while !tail.starts_with('}') {
            let (key, value, rest) = json_member(tail)?;
            if key == part {
                return Some(value);
            }
            tail = json_ws(rest.strip_prefix(',')?);
        }
        None
    }
}

// None means the preview does not implement the operation in this case.
// Err is a Plain error detected on validated input, not a preview limitation.
fn json_preview(raw: &str, path: &str, op: &str) -> Option<Result<Datum, String>> {
    if raw.len() > 4096 || path.len() > 4096 || path.contains('\0') {
        return None;
    }
    // Validate both UTF-8 string decoding and the structural budget, skipping
    // complete string tokens before counting braces and brackets.
    let mut cursor = raw;
    let mut containers = 0;
    loop {
        let boundary = cursor.find('"').unwrap_or(cursor.len());
        containers += cursor[..boundary].bytes().filter(|b| matches!(b, b'{' | b'[')).count();
        if containers > 32 { return None; }
        if boundary == cursor.len() { break; }
        let (text, rest) = json_token::<String>(&cursor[boundary..])?;
        if text.contains('\0') { return None; }
        cursor = rest;
    }
    let (mut fragment, rest) = json_raw(json_ws(raw))?;
    if !rest.is_empty() { return None; }
    if !path.is_empty() {
        for part in path.split('.') {
            match json_path_segment(fragment, part) {
                Some(value) => fragment = value,
                None if op == "json_shape" => return Some(Ok(Text("missing".into()))),
                None => return None,
            }
        }
    }
    if op == "json_int" {
        return match fragment.parse::<i64>() {
            Ok(value) => Some(Ok(Int(value))),
            Err(_) if fragment.as_bytes().first().is_some_and(|b| *b == b'-' || b.is_ascii_digit()) => {
                Some(Err(format!(
                    "At \"{path}\" there is {fragment}, which is not a whole number."
                )))
            }
            Err(_) => None,
        };
    }
    let value = match op {
        "json_bool" => Some(JsonBool(fragment.parse().ok()?)),
        "json_float" => {
            let n: f64 = fragment.parse().ok()?;
            // Limit preview display to values formatted identically by both
            // native frontends; other decimals are not implemented here.
            if !n.is_finite() || n.abs() >= 1e6 || n.fract().abs() != 0.5 {
                return None;
            }
            Some(JsonDecimal(n))
        }
        "json_shape" => Some(Text(match fragment.as_bytes().first()? {
            b'{' => "object", b'[' => "list", b'"' => "text", b't'|b'f' => "yes/no", b'n' => "nothing", _ => "number",
        }.into())),
        "json_items" => {
            let mut tail = json_ws(fragment.strip_prefix('[')?);
            let mut items = Vec::new();
            while !tail.starts_with(']') {
                if items.len() == 64 { return None; }
                let (value, rest) = json_raw(tail)?;
                items.push(Text(value.into()));
                if rest.starts_with(']') { break; }
                tail = json_ws(rest.strip_prefix(',')?);
            }
            Some(new_list(items))
        }
        "json_text" => Some(Text(serde_json::from_str(fragment).ok()?)),
        "json_json" => Some(Text(fragment.to_owned())),
        "json_keys" => {
            let mut tail = json_ws(fragment.strip_prefix('{')?);
            let mut keys = Vec::new();
            while !tail.starts_with('}') {
                let (key, _, rest) = json_member(tail)?;
                keys.push(Text(key));
                if rest.starts_with('}') { break; }
                tail = json_ws(rest.strip_prefix(',')?);
            }
            Some(new_list(keys))
        }
        _ => None,
    };
    Some(Ok(value?))
}

struct Fault {
    line: u32,
    kind: String,
    message: String,
}

struct CoreRun<'a> {
    types: &'a Types,
    stdin: std::cell::RefCell<std::str::SplitInclusive<'a, char>>,
    virtual_file: Option<VirtualFile<'a>>,
    command_depth: std::cell::Cell<u32>,
    line: std::cell::Cell<u32>,
    unsupported_line: std::cell::Cell<u32>,
    output_limit: std::cell::Cell<bool>,
    // Unsupported operations and preview resource limits never populate this.
    pending_fault: std::cell::RefCell<Option<Fault>>,
    caught_fault: std::cell::RefCell<Option<Fault>>,
}

impl CoreRun<'_> {
// Checked single-level inheritance only, including the previously supported
// flat choice families. The parser has already flattened inherited fields.
fn flat_leaf(&self, kind: &crate::core::Kind) -> bool {
    kind.members.is_empty() && (kind.parent.is_empty() || self.types.kinds().get(&kind.parent)
        .is_some_and(|root| root.parent.is_empty() && kind.fields.starts_with(&root.fields)
            && (root.members.is_empty() || root.fields.is_empty() && root.members.contains(&kind.name))))
}
fn accepts_kind(&self, actual: &crate::core::Kind, wanted: &crate::core::Kind) -> bool {
    self.flat_leaf(actual) && (std::rc::Rc::ptr_eq(actual, wanted)
        || (wanted.parent.is_empty() && actual.parent == wanted.name
            && actual.fields.starts_with(&wanted.fields)
            && (wanted.members.is_empty() || wanted.fields.is_empty() && wanted.members.contains(&actual.name))))
}
fn local_key(&self, e: &E) -> Option<String> {
    let Ex::Var(v) = &e.k else { return None; };
    if self.command_depth.get() > 0 && v.scope != "local" { return None; }
    Some(v.name.clone())
}
fn command_arg(&self, value: Datum, ty: &Ty) -> Option<Datum> {
    let Ty::C(con) = ty else { return None; };
    match (&value, con.name.as_str()) {
        (Int(_), "Int") | (Text(_), "Text") | (Decimal(_), "Float") => Some(value),
        (Record(actual, _), name) if name.starts_with("Kind:") => {
            let wanted = self.types.kinds().get(&name[5..])?;
            self.accepts_kind(actual, wanted).then_some(value)
        }
        _ => None,
    }
}

fn date_result<T>(&self, r: Result<T, crate::dates::preview::Failure>) -> Option<T> {
    match r {
        Ok(value) => Some(value),
        Err(crate::dates::preview::Failure::Date(message)) => self.raise("date", message),
        Err(crate::dates::preview::Failure::Unsupported) => None,
    }
}
fn pattern_result<T>(&self, source: &str, r: Result<T, crate::pattern::preview::Failure>) -> Option<T> {
    match r {
        Ok(value) => Some(value),
        Err(crate::pattern::preview::Failure::Invalid(why)) => self.raise("pattern",
            format!("The pattern \"{source}\" is not understood: {why}.")),
        Err(crate::pattern::preview::Failure::Limit) => None,
    }
}
fn raise<T>(&self, kind: &str, message: impl Into<String>) -> Option<T> {
    self.pending_fault.replace(Some(Fault {
        line: self.line.get(),
        kind: kind.into(),
        message: message.into(),
    }));
    None
}

fn money_too_large(&self) -> Option<Datum> {
    self.raise("money", "This amount of money is too large.")
}

fn money(&self, cents: i128, currency: Currency) -> Option<Datum> {
    match i64::try_from(cents) {
        Ok(cents) => Some(Money(cents, currency)),
        Err(_) => self.money_too_large(),
    }
}

fn money_part(&self, mut n: i128, mut d: i128, currency: Currency) -> Option<Datum> {
    if d == 0 {
        return self.raise("math", "Division by zero.");
    }
    if d < 0 {
        n = -n;
        d = -d;
    }
    let (mut a, mut b) = (n.abs(), d);
    while b != 0 {
        (a, b) = (b, a % b);
    }
    match (i64::try_from(n / a), i64::try_from(d / a)) {
        (Ok(n), Ok(d)) if n != i64::MIN => Some(MoneyPart(n, d, currency)),
        _ => self.money_too_large(),
    }
}

fn exact_too_large(&self) -> Option<Datum> {
    self.raise("math", "This exact number is too large.")
}

fn ratio_op(&self, op: &str, left: Datum, right: Datum) -> Option<Datum> {
    let (a, b) = ratio_parts(left)?;
    let (c, d) = ratio_parts(right)?;
    // Components exclude i64::MIN, so even the sum of two cross products fits i128.
    let (mut n, mut q) = match op {
        "+" => (a * d + c * b, b * d),
        "-" => (a * d - c * b, b * d),
        "*" => (a * c, b * d),
        "/" => (a * d, b * c),
        _ => return None,
    };
    if q == 0 {
        return self.raise("math", "Division by zero.");
    }
    if q < 0 {
        n = -n;
        q = -q;
    }
    let (mut x, mut y) = (n.abs(), q);
    while y != 0 {
        (x, y) = (y, x % y);
    }
    match (i64::try_from(n / x), i64::try_from(q / x)) {
        (Ok(n), Ok(d)) if n != i64::MIN => Some(Ratio(n, d)),
        _ => self.exact_too_large(),
    }
}

fn invoke(&self, d:Datum,args:Vec<Datum>)->Option<Datum>{
    let Closure(e,mut f)=d else{return None};
    let Ex::Lambda{params,body,..}=&e.k else{return None};
    if args.len()!=params.len(){return None}
    f.extend(params.iter().cloned().zip(args));
    self.eval(body,&mut f)
}
fn eval(&self, e:&E,f:&mut Frame)->Option<Datum>{
    Some(match &e.k{
        Ex::Builtin(op,args) if matches!(op.as_str(), "json_text" | "json_json" | "json_keys" | "json_bool" | "json_int" | "json_float" | "json_shape" | "json_items") && args.len() == 2 => {
            let Text(path) = self.eval(&args[0], f)? else { return None; };
            let Text(raw) = self.eval(&args[1], f)? else { return None; };
            match json_preview(&raw, &path, op)? {
                Ok(value) => value,
                Err(message) => return self.raise("json", message),
            }
        }
        Ex::ErrorText => Text(self.caught_fault.borrow().as_ref()?.message.clone()),
        Ex::Builtin(op, args) if op == "error_kind" && args.is_empty() => {
            Text(self.caught_fault.borrow().as_ref()?.kind.clone())
        }
        Ex::ToMoney { expr, currency, digits, source, cents, .. } => {
            let currency = match (currency.as_str(), *digits) {
                ("usd", 2) => Currency::Dollars,
                ("eur", 2) => Currency::Euros,
                ("jpy", 0) => Currency::Yen,
                _ => return None,
            };
            match source.borrow().as_str() {
                "written" => Money(cents.get(), currency),
                "int" => {
                    let n = i128::from(number(self.eval(expr, f)?)?);
                    self.money(n * i128::from(currency.scale()), currency)?
                }
                _ => return None,
            }
        }
        Ex::Builtin(op, args) if matches!(op.as_str(), "in_zone" | "date_format" | "date_read") && args.len() == 2 => {
            let Text(text)=self.eval(&args[0],f)? else{return None;};
            let Text(extra)=self.eval(&args[1],f)? else{return None;};
            let result=match op.as_str() {
                "in_zone"=>crate::dates::preview::in_zone(&text,&extra),
                "date_format"=>crate::dates::preview::format(&text,&extra),
                "date_read"=>crate::dates::preview::read(&text,&extra),
                _=>return None,
            };
            Text(self.date_result(result)?)
        }
        Ex::Builtin(op,args) if crate::types::date_unit(op).is_some() && args.len()==2 => {
            let unit=crate::types::date_unit(op)?;
            let Text(text)=self.eval(&args[0],f)? else{return None;};
            if op.ends_with("_between") {
                let Text(other)=self.eval(&args[1],f)? else{return None;};
                Int(self.date_result(crate::dates::preview::between(&text,&other,unit))?)
            } else {
                let n=number(self.eval(&args[1],f)?)?;
                Text(self.date_result(crate::dates::preview::add(&text,n,unit,op.ends_with("_before")))?)
            }
        }
        Ex::Builtin(op, args) if op == "file_text" && args.len()==1 => {
            // No default file capability: denial is not a catchable Plain I/O error.
            let file=self.virtual_file?;
            let Text(name)=self.eval(&args[0],f)? else {return None;};
            if !neutral_name(&name) {return None;}
            if name!=file.name {
                return self.raise("file",format!("I can't read the file \"{name}\"."));
            }
            Text(file.text.to_owned())
        }
        Ex::Builtin(op, args) if op == "pattern_all" && args.len() == 2 => {
            let Text(source) = self.eval(&args[0],f)? else { return None; };
            let Text(text) = self.eval(&args[1],f)? else { return None; };
            let values=self.pattern_result(&source,crate::pattern::preview::all(&text,&source))?;
            new_list(values.into_iter().map(Text).collect())
        }
        Ex::Builtin(op, args) if op == "pattern_replace" && args.len() == 3 => {
            let Text(text) = self.eval(&args[0],f)? else { return None; };
            let Text(source) = self.eval(&args[1],f)? else { return None; };
            let Text(by) = self.eval(&args[2],f)? else { return None; };
            Text(self.pattern_result(&source,crate::pattern::preview::replace(&text,&source,&by))?)
        }
        Ex::Builtin(op, args) if op == "sum" && args.len() == 1 => {
            let values = list(self.eval(&args[0], f)?)?;
            // Up to two finite binary64 values: no summation algorithm divergence
            // between native sequential accumulation and Python's newer sum().
            if matches!(self.types.of(e), Ty::C(c) if c.name == "Float") {
                if values.is_empty() || values.len() > 2 { return None; }
                let mut total = 0.0;
                for value in values {
                    let Decimal(x) = value else { return None; };
                    if !x.is_finite() || x.abs() > 1e6 { return None; }
                    total += x;
                }
                return Some(Decimal(total));
            }
            let Money(_, currency) = *values.first()? else { return None; };
            let mut total = 0_i128;
            for value in values {
                let Money(cents, unit) = value else { return None; };
                if unit != currency { return None; }
                total += i128::from(cents);
            }
            self.money(total, currency)?
        }
        Ex::Builtin(op, args) if op == "pad" && args.len() == 2 => {
            let Text(mut text) = self.eval(&args[0], f)? else { return None; };
            let width = number(self.eval(&args[1], f)?)?;
            if !text.is_ascii() || !(0..=1024).contains(&width) { return None; }
            let extra = (width as usize).saturating_sub(text.len());
            text.extend(std::iter::repeat_n(' ', extra));
            Text(text)
        }
        Ex::Builtin(op, args) if op == "to_json" && args.len() == 1 => {
            match self.eval(&args[0], f)? {
                Money(n, currency) => {
                    let scale = currency.scale();
                    // Stay in the fixed-spelling intersection of Python JSON and the native writer.
                    if n.unsigned_abs() > 99999999 || (n != 0 && n % (scale * 10) == 0) { return None; }
                    Text(crate::pyfmt::float_repr(n as f64 / scale as f64))
                }
                Record(kind, fields) if kind.parent.is_empty() && kind.members.is_empty() => {
                    let mut items = Vec::new();
                    for (field, ty) in self.types.kind_fields(&kind) {
                        let (name, optional) = simple_json_type(&ty)?;
                        let key = serde_json::to_string(&field).ok()?;
                        let value = match fields.get(&field)? {
                            Text(t) if name == "Text" && !t.contains('\0') => serde_json::to_string(t).ok()?,
                            Int(n) if name == "Int" => n.to_string(),
                            Nothing if optional => "null".into(),
                            _ => return None,
                        };
                        items.push(format!("{key}: {value}"));
                    }
                    Text(format!("{{{}}}", items.join(", ")))
                }
                _ => return None,
            }
        }
        Ex::FromJson(x, crate::core::Spec::Kind(kind), cast)
            if !cast.get() && kind.parent.is_empty() && kind.members.is_empty() => {
            let Text(raw) = self.eval(x, f)? else { return None; };
            let object = simple_json_object(&raw)?;
            let mut fields = Frame::new();
            for (field, ty) in self.types.kind_fields(kind) {
                let (name, optional) = simple_json_type(&ty)?;
                let display = kind.field_display.get(&field)?;
                let value = object.get(&field).or_else(|| object.get(display));
                let data = match (value.copied(), name, optional) {
                    (None | Some("null"), _, true) => Nothing,
                    (None | Some("null"), "Int", false) => Int(0),
                    (None | Some("null"), "Text", false) => Text(String::new()),
                    (Some(raw), "Int", _) => Int(raw.parse::<i64>().ok()?),
                    (Some(raw), "Text", _) => {
                        let text: String = serde_json::from_str(raw).ok()?;
                        if text.contains('\0') { return None; }
                        Text(text)
                    }
                    _ => return None,
                };
                fields.insert(field, data);
            }
            Record(kind.clone(), fields)
        }
        Ex::Dec(n) => Decimal(*n),
        Ex::Builtin(op, args) if op == "to_exact" && args.len() == 1 => {
            let value = self.eval(&args[0], f)?;
            let parts = match value {
                Int(n) if n != i64::MIN => Some((n, 1)),
                Int(_) => return None,
                Ratio(n, d) => Some((n, d)),
                Decimal(n) if matches!(&args[0].k, Ex::Dec(_)) => {
                    crate::llvm::exact_of(&crate::pyfmt::float_repr(n))
                }
                Text(text) => {
                    // Reject syntax outside the preview's bounded decimal input subset.
                    if text.len() > 17 || !text.bytes().any(|b| b.is_ascii_digit())
                        || !text.bytes().all(|b| b.is_ascii_digit() || b == b'.')
                        || text.matches('.').count() > 1 {
                        return None;
                    }
                    crate::llvm::exact_of(&text)
                }
                _ => return None,
            };
            match parts {
                Some((n, d)) => Ratio(n, d),
                None => return self.exact_too_large(),
            }
        }
        Ex::Builtin(op, args) if op == "to_float" && args.len() == 1 => {
            let Ratio(n, d) = self.eval(&args[0], f)? else { return None; };
            if n.abs() > 999999 || !matches!(d, 1 | 2) {
                return None;
            }
            Decimal(n as f64 / d as f64)
        }
        Ex::Builtin(op, args) if op == "decimals" && args.len() == 2 => {
            let value = self.eval(&args[0], f)?;
            let requested = number(self.eval(&args[1], f)?)?;
            if let Decimal(n) = value {
                if !n.is_finite() || n.abs() > 1e7 { return None; }
                let places = requested.clamp(0, 20) as usize;
                return Some(Text(format!("{n:.places$}")));
            }
            let Ratio(n, d) = value else { return None; };
            let places = requested.clamp(0, 18) as usize;
            let scale = 10_i128.pow(places as u32);
            let q = away(i128::from(n) * scale, i128::from(d));
            let mag = q.abs();
            let sign = if q < 0 { "-" } else { "" };
            Text(if places == 0 {
                q.to_string()
            } else {
                format!("{sign}{}.{:0places$}", mag / scale, mag % scale)
            })
        }
        Ex::Builtin(op, args) if matches!(op.as_str(), "round" | "round_up" | "round_down") && args.len() == 1 => {
            match self.eval(&args[0], f)? {
                MoneyPart(n, d, currency) => {
                    let (n, d) = (i128::from(n), i128::from(d));
                    let (q, r) = (n / d, n % d);
                    let cents = match op.as_str() {
                        "round_up" => q + i128::from(r > 0),
                        "round_down" => q - i128::from(r < 0),
                        _ => away(n, d),
                    };
                    self.money(cents, currency)?
                }
                Ratio(n, d) if op == "round" && n.abs() <= (1_i64 << 53) => {
                    // The reference rounds through a binary64 intermediate.
                    Int(i64::try_from(away(n.into(), d.into())).ok()?)
                }
                _ => return None,
            }
        }
        Ex::Builtin(name, args) if name == "squared" && args.len() == 1 => {
            let Decimal(n) = self.eval(&args[0], f)? else { return None; };
            if !n.is_finite() || n.abs() > 1e3 { return None; }
            Decimal(n * n)
        }
        Ex::Nothing => Nothing,
        Ex::Num(n)=>Int(*n), Ex::Text(t)=>Text(t.clone()),
        Ex::Var(_)=>f.get(&self.local_key(e)?)?.clone(),
        Ex::ListLit(xs)=>new_list(xs.iter().map(|x|self.eval(x,f)).collect::<Option<_>>()?),
        // Plain scalar records, including direct inheritance; no field mutation.
        Ex::New(kind, values) if self.flat_leaf(kind) => {
            let mut fields = Frame::new();
            let specs = kind.field_specs.borrow();
            for (field, value) in values {
                if !kind.fields.contains(field) { return None; }
                let value = self.eval(value, f)?;
                if !kind.parent.is_empty() {
                    // A sum member is new in this preview. Keep its scalar field
                    // values typed rather than silently skipping native coercions.
                    let ty = self.types.kind_fields(kind).into_iter().find(|(name, _)| name == field)?.1;
                    let Ty::C(con) = ty else { return None; };
                    if !matches!((&value, con.name.as_str()), (Int(_), "Int") | (Text(_), "Text") | (Decimal(_), "Float")) {
                        return None;
                    }
                }
                let optional = matches!(specs.get(field), Some(crate::core::Spec::Maybe(spec))
                    if matches!(spec.as_ref(), crate::core::Spec::Int | crate::core::Spec::Text));
                if !(matches!(value, Int(_) | Text(_) | Money(..))
                    || matches!(value, Decimal(n) if n.is_finite()) && self.types.kind_fields(kind).iter().any(|(name, t)| name == field && matches!(t, Ty::C(c) if c.name == "Float"))
                    || optional && matches!(value, Nothing))
                    || fields.insert(field.clone(), value).is_some() { return None; }
            }
            for field in &kind.fields {
                if fields.contains_key(field) { continue; }
                if !matches!(specs.get(field), Some(crate::core::Spec::Maybe(spec))
                    if matches!(spec.as_ref(), crate::core::Spec::Int | crate::core::Spec::Text)) {
                    return None;
                }
                fields.insert(field.clone(), Nothing);
            }
            Record(kind.clone(), fields)
        }
        Ex::Builtin(name, args) if name == "or_else" && args.len() == 2 => {
            // The native and reference implementations evaluate both operands eagerly.
            let value = self.eval(&args[0], f)?;
            let default = self.eval(&args[1], f)?;
            if !matches!(default, Int(_) | Text(_)) { return None; }
            match (value, default) {
                (Nothing, fallback) => fallback,
                (value @ Int(_), Int(_)) | (value @ Text(_), Text(_)) => value,
                _ => return None,
            }
        }
        Ex::IsKind(object, kind) => {
            match self.eval(object, f)? {
                Record(actual, _) if self.flat_leaf(&actual) => {
                    Int(i64::from(self.accepts_kind(&actual, kind)))
                }
                Nothing => Int(0),
                _ => return None,
            }
        }
        Ex::FromJson(object, crate::core::Spec::Kind(kind), cast)
            if cast.get() && self.flat_leaf(kind) => {
            let value = self.eval(object, f)?;
            if !matches!(&value, Record(actual, _) if self.accepts_kind(actual, kind)) { return None; }
            value
        }
        Ex::Builtin(name, args) if name == "kind_name" && args.len() == 1 => {
            match self.eval(&args[0], f)? {
                Record(kind, _) if self.flat_leaf(&kind) => Text(kind.name.clone()),
                Nothing => Text("nothing".into()),
                _ => return None,
            }
        }
        Ex::Slice(text, first, last) => {
            let Text(text) = self.eval(text, f)? else { return None; };
            let first = number(self.eval(first, f)?)?.max(1);
            let last = number(self.eval(last, f)?)?;
            if !text.is_ascii() || text.contains('\0') { return None; }
            let end = last.min(text.len() as i64);
            Text(if first <= end { text[(first - 1) as usize .. end as usize].to_owned() }
                else { String::new() })
        }
        Ex::Field { obj, field, kind, .. } => {
            let Record(actual, fields) = self.eval(obj, f)? else { return None; };
            let expected = kind.borrow();
            let expected = expected.as_ref()?;
            if !self.accepts_kind(&actual, expected) || !expected.fields.contains(field) { return None; }
            fields.get(field)?.clone()
        }
        Ex::Index { container, index, kind } if kind.borrow().as_str() == "list" => {
            let values = list(self.eval(container, f)?)?;
            let i = if let Some(index) = index {
                let i = number(self.eval(index, f)?)?;
                // The native runtime reserves -1 for its implicit-last sentinel;
                // do not expose that as an explicit index.
                if i == -1 { return None; }
                i
            } else {
                if values.is_empty() { return self.raise("list", "There is no last item: the list is empty."); }
                values.len() as i64
            };
            if i < 1 || i > i64::try_from(values.len()).ok()? {
                return self.raise("list", format!("There is no item {i}: the list has {} item{}.", values.len(),
                    if values.len() == 1 { "" } else { "s" }));
            }
            values[(i - 1) as usize].clone()
        }
        Ex::Bin(op,l,r)=>{
            let a = self.eval(l, f)?;
            let b = self.eval(r, f)?;
            match (&a, &b, op.as_str()) {
                (Money(a, c), Money(b, d), op @ ("+" | "-")) if c == d => {
                    let (a, b) = (i128::from(*a), i128::from(*b));
                    return self.money(if op == "+" { a + b } else { a - b }, *c);
                }
                (Money(a, c), Int(b), "*") | (Int(b), Money(a, c), "*") => {
                    return self.money(i128::from(*a) * i128::from(*b), *c);
                }
                (Money(a, c), Int(b), "/") => {
                    return self.money_part(i128::from(*a), i128::from(*b), *c);
                }
                (Money(a, c), Decimal(b), op @ ("*" | "/")) if matches!(&r.k, Ex::Dec(_)) => {
                    let (coeff, digits) = crate::types::decimal_parts(*b);
                    if !(0..=9).contains(&digits) { return None; }
                    let scale = 10_i128.pow(digits as u32);
                    return if op == "*" {
                        self.money_part(i128::from(*a).checked_mul(coeff)?, scale, *c)
                    } else {
                        self.money_part(i128::from(*a).checked_mul(scale)?, coeff, *c)
                    };
                }
                _ => {}
            }
            if matches!(a, Ratio(..)) || matches!(b, Ratio(..)) {
                return self.ratio_op(op, a, b);
            }
            if let (Decimal(x), Decimal(y)) = (&a, &b) {
                return match op.as_str() {
                    "+" => Some(Decimal(x + y)),
                    "*" if x.is_finite() && y.is_finite() && x.abs() <= 1e6 && y.abs() <= 1e6
                        && (x*y).abs() <= 1e7 => Some(Decimal(x * y)),
                    _ => None,
                };
            }
            let a = number(a)?;
            let b = number(b)?;
            Int(match op.as_str(){
                "+"=>a.wrapping_add(b),"-"=>a.wrapping_sub(b),"*"=>a.wrapping_mul(b),
                "/" | "%" => {
                    if b == 0 {
                        return self.raise("math", "Division by zero.");
                    }
                    if op == "/" { a.wrapping_div(b) } else { a.wrapping_rem(b) }
                },
                _=>return None
            })
        }
        Ex::Cmp{op,left,right,..} if matches!(op.as_str(),"pattern" | "pattern_in") => {
            let Text(text) = self.eval(left,f)? else {return None;};
            let Text(source) = self.eval(right,f)? else {return None;};
            Int(i64::from(self.pattern_result(&source,
                crate::pattern::preview::matches(&text,&source,op=="pattern"))?))
        }
        Ex::Cmp{op,left,right,..}=>{
            let a=self.eval(left,f)?;
            let b=self.eval(right,f)?;
            Int(match (a,b){
                (Nothing, Nothing) if matches!(op.as_str(), "==" | "!=") => op == "==",
                (Nothing, Int(_) | Text(_)) | (Int(_) | Text(_), Nothing)
                    if matches!(op.as_str(), "==" | "!=") => op == "!=",
                (Text(x), Text(y)) if op == "==" && !x.contains('\0') && !y.contains('\0') => x == y,
                (Text(x),Text(y)) if op=="starts" && x.is_ascii() && y.is_ascii()=>x.to_lowercase().starts_with(&y.to_lowercase()),
                (Money(a, c), Money(b, d)) if c == d && op == "==" => a == b,
                (Ratio(n, d), Int(k)) | (Int(k), Ratio(n, d)) if op == "==" && k != i64::MIN => d == 1 && n == k,
                (Ratio(a, b), Ratio(c, d)) if op == "==" => a == c && b == d,
                (Decimal(a), Decimal(b)) if op == "!=" => a != b,
                (Int(x),Int(y))=>match op.as_str(){
                    "=="=>x==y,">"=>x>y,">="=>x>=y,"<"=>x<y,"<="=>x<=y,_=>return None
                },_=>return None
            } as i64)
        }
        Ex::Builtin(name, args) if name == "length" && args.len() == 1 => {
            match self.eval(&args[0], f)? {
                Text(t) if !t.contains('\0') => Int(t.chars().count() as i64),
                List(items) => Int(items.borrow().len() as i64),
                _ => return None,
            }
        }
        Ex::Builtin(name,args) if name=="largest"=>{
            Int(list(self.eval(args.first()?,f)?)?.into_iter().map(number).collect::<Option<Vec<_>>>()?.into_iter().max()?)
        }
        Ex::Builtin(name, args) if name == "average" && args.len() == 1 => {
            if !matches!(self.types.of(e), Ty::C(c) if c.name == "Float") { return None; }
            let items = list(self.eval(&args[0], f)?)?;
            if items.is_empty() { return self.raise("list", "There is no average of an empty list."); }
            // Native and reference both use numeric accumulation. Reject risky
            // rounding/cancellation outside a bounded decimal-tenths subset.
            let mut sum = 0i64;
            let mut sequential = 0.0;
            for item in &items {
                let Decimal(n) = item else { return None; };
                if !n.is_finite() || n.abs() > 10000. || (n * 10.).fract() != 0. { return None; }
                sum = sum.checked_add((n * 10.) as i64)?;
                sequential += n;
            }
            let exact = sum as f64 / (10. * items.len() as f64);
            let native = sequential / items.len() as f64;
            if safe_decimal_text(native)? != safe_decimal_text(exact)? { return None; }
            Decimal(native)
        }
        Ex::BestBy { var, items, key: by, largest } if preview_order_key(by) => {
            let values = list(self.eval(items, f)?)?;
            if values.is_empty() { return self.raise("list", format!("There is no {} item in an empty list.", if *largest {"largest"} else {"smallest"})); }
            let mut best: Option<(Datum, Datum)> = None;
            for item in values {
                f.insert(self.local_key(var)?, item.clone());
                let score = self.eval(by, f)?;
                let replace = match &best {
                    None => true,
                    Some((_, previous)) => if *largest { scalar_order(&score, previous)?.is_gt() } else { scalar_order(&score, previous)?.is_lt() },
                };
                scalar_order(&score, &score)?;
                if replace { best = Some((item, score)); }
            }
            best?.0
        }
        Ex::Call{func,args}=>{
            let fun=func.borrow();
            let mut frame=Frame::new();
            for (p,a) in fun.params.iter().zip(args){frame.insert(p.clone(),self.eval(a,f)?);}
            let line = self.line.get();
            let result = self.block(&fun.body.borrow(), &mut frame, &mut String::new(), false);
            self.line.set(line);
            result??
        }
        Ex::Lambda{captures,..}=>{
            let mut frame=Frame::new();
            for (inner,outer) in captures{frame.insert(key(inner)?,self.eval(outer,f)?);}
            Closure(e.clone(),frame)
        }
        Ex::Apply{func,args}=>self.invoke(self.eval(func,f)?,args.iter().map(|x|self.eval(x,f)).collect::<Option<_>>()?)?,
        Ex::Comprehension{var,items,expr,cond}=>{
            let mut result=vec![];
            let mut local=f.clone();
            for d in list(self.eval(items,f)?)?{
                local.insert(key(var)?,d.clone());
                if let Some(c)=cond{if !condition(self.eval(c,&mut local)?)?{continue}}
                result.push(if let Some(x)=expr{self.eval(x,&mut local)?}else{d});
            }
            new_list(result)
        }
        // Sequential reference semantics, not a browser thread pool.
        Ex::Parallel{items,value,keep}=>{
            let mut result=vec![];
            for d in list(self.eval(items,f)?)?{
                if let Some(k)=keep{if !condition(self.invoke(self.eval(k,f)?,vec![d.clone()])?)?{continue}}
                result.push(if let Some(v)=value{self.invoke(self.eval(v,f)?,vec![d])?}else{d});
            }
            new_list(result)
        }
        _=>return None
    })
}
fn glue(&self, parts: &[E], f: &mut Frame, limit: usize) -> Option<String> {
    let mut line = String::new();
    for part in parts {
        let text = show(self.eval(part, f)?)?;
        let space = !text.is_empty() && !line.is_empty()
            && !line.ends_with([' ', '\n', '\r', '\t', '(', '['])
            && !text.starts_with([' ', '\n', '\r', '\t', '.', ',', '!', '?', ';', ':', ')', ']']);
        if line.len() + text.len() + usize::from(space) >= limit {
            self.output_limit.set(true);
            return None;
        }
        if space { line.push(' '); }
        line.push_str(&text);
    }
    if line.len() >= limit {
        self.output_limit.set(true);
        return None;
    }
    Some(line)
}

// Execute checked, output-capable commands in their own frame. Family bodies
// already contain checked kind tests and casts, so use those rather than
// reimplementing overload resolution from source names.
fn command(&self, expr: &E, caller: &mut Frame, out: &mut String) -> Option<()> {
    let Ex::Call { func, args } = &expr.k else { return None; };
    let fun = func.borrow();
    if fun.returns || fun.params.len() != args.len() { return None; }
    let mut frame = Frame::new();
    let param_types = self.types.param_types(&fun);
    if param_types.len() != fun.params.len() { return None; }
    for ((param, arg), ty) in fun.params.iter().zip(args).zip(param_types) {
        frame.insert(param.clone(), self.command_arg(self.eval(arg, caller)?, &ty)?);
    }
    let line = self.line.get();
    let depth = self.command_depth.get();
    if depth >= 32 { return None; }
    self.command_depth.set(depth + 1);
    let result = self.block(&fun.body.borrow(), &mut frame, out, true);
    self.command_depth.set(depth);
    self.line.set(line);
    match result { Some(None) => Some(()), _ => None }
}

// Standard input is an explicitly supplied transcript, not a live prompt
// service. Prompt and retry bytes match the native terminal with redirected
// stdin (no terminal-driver echo of the typed answers).
fn prompt_bytes(&self,out:&mut String,text:&str)->Option<()> {
    if text.len()>MAX_CONSOLE_OUTPUT-out.len() {
        self.output_limit.set(true); return None;
    }
    out.push_str(text);
    Some(())
}
fn ask(&self,prompt:&str,ty:&Ty,out:&mut String)->Option<Datum> {
    let Ty::C(con)=ty else {return None;};
    if !matches!(con.name.as_str(),"Text"|"Int"|"Float") || prompt.contains('\0') {return None;}
    let add_space=!prompt.is_empty()&&!prompt.ends_with([' ','\n']);
    if prompt.len()+usize::from(add_space)>MAX_CONSOLE_OUTPUT { self.output_limit.set(true);return None; }
    let mut display=prompt.to_owned();
    if add_space {display.push(' ');}
    loop {
        self.prompt_bytes(out,&display)?;
        let line=self.stdin.borrow_mut().next();
        let Some(line)=line else {return self.raise("input","There is no more input to read.");};
        let line=line.strip_suffix('\n').unwrap_or(line);
        let line=line.strip_suffix('\r').unwrap_or(line);
        if con.name=="Text" {return Some(Text(line.to_owned()));}
        let text=line.trim_matches([' ','\t','\r','\n']);
        let digits=text.strip_prefix(['+','-']).unwrap_or(text);
        if con.name=="Int" {
            if !digits.is_empty()&&digits.len()<=18&&digits.bytes().all(|b|b.is_ascii_digit()) {
                return text.parse().ok().map(Int);
            }
            self.prompt_bytes(out,"Please type a whole number.\n")?;
        } else {
            let mut parts=digits.split('.');
            let whole=parts.next()?;
            let valid_digits=|part:&str|!part.is_empty()&&part.bytes().all(|b|b.is_ascii_digit());
            if valid_digits(whole)&&parts.next().is_none_or(valid_digits)&&parts.next().is_none() {
                // Native strtod truncates very long lexemes. Never guess those
                // or expose non-finite results in this bounded preview.
                if text.len()>128 {return None;}
                let n=text.parse::<f64>().ok()?;
                return n.is_finite().then_some(Decimal(n));
            }
            self.prompt_bytes(out,"Please type a number.\n")?;
        }
    }
}
fn block(&self, body:&[S],f:&mut Frame,out:&mut String,console:bool)->Option<Option<Datum>>{
    let result = self.block_inner(body, f, out, console);
    if result.is_none() && self.pending_fault.borrow().is_none() && !self.output_limit.get()
        && self.unsupported_line.get() == 0 {
        // Capture before a caller restores its own line. The direct emitter's
        // refusal often only identifies why the Core fallback was selected.
        self.unsupported_line.set(self.line.get());
    }
    result
}
fn block_inner(&self, body:&[S],f:&mut Frame,out:&mut String,console:bool)->Option<Option<Datum>>{
    for s in body{
        self.line.set(s.line);
        match &s.k{
            St::FuncDef(_)=>{},
            St::CallStmt(expr) if console => self.command(expr, f, out)?,
            St::Assign{target,expr}=>{let d=self.eval(expr,f)?;f.insert(self.local_key(target)?,d);}
            St::AddTo{target,expr,kind,..} if console && kind.borrow().as_str() == "list" => {
                let List(items) = self.eval(target,f)? else { return None; };
                let value = self.eval(expr,f)?;
                let Ty::C(t) = self.types.of(target) else { return None; };
                if t.name != "List" { return None; }
                let accepted = self.command_arg(value, t.args.first()?)?;
                items.borrow_mut().push(accepted);
            }
            St::Sort {items, var: Some(var), key: Some(by), descending} if console && preview_order_key(by) => {
                let List(items) = self.eval(items, f)? else { return None; };
                let snapshot = items.borrow().clone();
                let mut keyed = Vec::new();
                for item in snapshot {
                    f.insert(self.local_key(var)?, item.clone());
                    let score = self.eval(by,f)?;
                    scalar_order(&score,&score)?;
                    if let Some((_, first)) = keyed.first() { scalar_order(&score, first)?; }
                    keyed.push((item, score));
                }
                keyed.sort_by(|a,b| {
                    let cmp = scalar_order(&a.1,&b.1).expect("validated key types");
                    if *descending { cmp.reverse() } else { cmp }
                });
                *items.borrow_mut() = keyed.into_iter().map(|(item, _)| item).collect();
            }
            St::AddTo{target,expr,..}=>{
                let a = self.eval(target, f)?;
                let b = self.eval(expr, f)?;
                let value = if matches!(a, Ratio(..)) || matches!(b, Ratio(..)) {
                    self.ratio_op("+", a, b)?
                } else {
                    Int(number(a)?.wrapping_add(number(b)?))
                };
                f.insert(self.local_key(target)?, value);
            }
            St::Ask { prompt, target } if console => {
                let name=self.local_key(target)?;
                let display=show(self.eval(prompt,f)?)?;
                let value=self.ask(&display,&self.types.of(target),out)?;
                f.insert(name,value);
            }
            St::Print(parts) if console => {
                let line = self.glue(parts, f, MAX_CONSOLE_OUTPUT - out.len())?;
                out.push_str(&line);
                out.push('\n');
            }
            St::Fail(parts, kind) => {
                let message = self.glue(parts, f, MAX_CONSOLE_OUTPUT)?;
                return self.raise(if kind.is_empty() { "failure" } else { kind }, message);
            }
            St::While{cond,body}=>while { self.line.set(s.line); condition(self.eval(cond,f)?)? } {
                if let Some(d)=self.block(&body.borrow(),f,out,console)?{return Some(Some(d))}
            },
            St::If{cond,then,else_}=>{
                let other=else_.borrow();
                let yes=then.borrow();
                let arm=if condition(self.eval(cond,f)?)?{yes.as_slice()}else{other.as_deref().unwrap_or_default()};
                if let Some(d)=self.block(arm,f,out,console)?{return Some(Some(d))}
            }
            St::ForEach{var,items,body,..}=>{
                let List(values) = self.eval(items,f)? else { return None; };
                let mut i = 0;
                loop {
                    let next = values.borrow().get(i).cloned();
                    let Some(d) = next else { break; };
                    i += 1;
                    f.insert(self.local_key(var)?,d);
                    if let Some(d)=self.block(&body.borrow(),f,out,console)?{return Some(Some(d))}
                }
            }
            St::Try { body, handler } if !crate::core::is_as_one(s) => {
                match self.block(&body.borrow(), f, out, console) {
                    Some(Some(d)) => return Some(Some(d)),
                    Some(None) => {}
                    None => {
                        let fault = self.pending_fault.take()?;
                        self.caught_fault.replace(Some(fault));
                        if let Some(arm) = handler.borrow().as_ref() {
                            if let Some(d) = self.block(arm, f, out, console)? {
                                return Some(Some(d));
                            }
                        }
                    }
                }
            }
            St::Return(Some(x))=>return Some(Some(self.eval(x,f)?)),
            _=>return None
        }
    }
    Some(None)
}
}

fn interpret(body: &[S], types: &Types, stdin: &str, virtual_file: Option<VirtualFile<'_>>) -> Result<Value,u32> {
    let mut out = String::new();
    let run = CoreRun { types, stdin: std::cell::RefCell::new(stdin.split_inclusive('\n')), virtual_file, command_depth: Default::default(), line: Default::default(), unsupported_line: Default::default(), output_limit: Default::default(), pending_fault: Default::default(), caught_fault: Default::default() };
    if run.block(body, &mut Frame::new(), &mut out, true).is_some() {
        Ok(json!({"ok": true, "console": out}))
    } else {
        if run.output_limit.get() {
            return Ok(json!({
                "ok": true, "console": out,
                "runtime_error": "The program exceeded the output limit."
            }));
        }
        let fault = run.pending_fault.take().ok_or_else(|| run.unsupported_line.get())?;
        Ok(json!({
            "ok": true, "console": out,
            "runtime_error": format!("line {}: {}", fault.line, fault.message)
        }))
    }
}
