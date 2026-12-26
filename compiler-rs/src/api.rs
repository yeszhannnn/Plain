//! OpenAPI documentation for an app's JSON replies. Mirrors plainc/api.py.

use serde_json::{json, Map, Value};

use crate::core::{stmt_exprs, walk, walk_expr, Ex, Spec, S};
use crate::parser::Kinds;
use std::collections::HashSet;
use crate::syntax::{EngError, Res};
use crate::types::{Ty, Types};

fn schema(t: &Ty, types: &Types, components: &mut Map<String, Value>) -> Value {
    let name = t.name();
    if let Some(kind) = name.strip_prefix("Kind:") {
        if !components.contains_key(kind) {
            components.insert(kind.into(), Value::Null);
            let info = &types.kinds()[kind];
            let properties: Map<String, Value> = types.kind_fields(info).iter().map(|(field, t)| {
                (info.field_display[field].replace(' ', "_"), schema(t, types, components))
            }).collect();
            let required: Vec<_> = properties.keys().collect();
            let object = json!({"type": "object", "properties": properties, "required": required});
            components.insert(kind.into(), object);
        }
        return json!({"anyOf": [{"$ref": format!("#/components/schemas/{}", kind)}, {"type": "null"}]});
    }
    match name {
        "List" => json!({"type": "array", "items": schema(t.arg(0), types, components)}),
        "Map" => json!({"type": "object", "additionalProperties": schema(t.arg(1), types, components)}),
        "Maybe" => json!({"anyOf": [schema(t.arg(0), types, components), {"type": "null"}]}),
        "Int" => json!({"type": "integer"}),
        "Text" => json!({"type": "string"}),
        "Bool" => json!({"type": "boolean"}),
        "Float" | "Ratio" => json!({"type": "number"}),
        n if n.starts_with("Money:") => json!({"type": "number"}),
        _ => json!({"type": "null"}),
    }
}

fn response(description: &str, content: Value) -> Value {
    json!({"description": description, "content": {"application/json": {"schema": content}}})
}

/// A list the app serves: the list and new things at its address, each thing at its own.
fn records(paths: &mut Map<String, Value>, components: &mut Map<String, Value>, types: &Types, t: &Ty, said: [&str; 4], st: &S) -> Res<()> {
    let [address, key, reading, writing] = said;
    if t.name() != "List" || !t.arg(0).name().starts_with("Kind:") {
        return Err(EngError::new("An app API serves a list of things with fields.", st.line, &st.file));
    }
    let thing = schema(t.arg(0), types, components)["anyOf"][0].take();
    let kind = &t.arg(0).name()[5..];
    let info = &types.kinds()[kind];
    let needed: Vec<String> = types.kind_fields(info).iter().filter(|(_, t)| t.name() != "Maybe")
        .map(|(f, _)| info.field_display[f].replace(' ', "_")).collect();
    let some = json!({"type": "object", "properties": components[kind]["properties"], "additionalProperties": false});
    let mut whole = some.clone();
    whole["required"] = json!(needed);
    let err = json!({"type": "object", "properties": {"error": {"type": "string"}, "in": {"type": "string"}, "field": {"type": "string"}},
        "required": ["error"]});
    let token = json!({"name": "X-Plain-CSRF", "in": "header", "required": true, "schema": {"type": "string"}});
    let one = json!({"name": key, "in": "path", "required": true, "schema": {"type": "string"}});
    let op = |code: &str, good: Value, errors: &[&str], access: &str, parameters: Vec<&Value>, body: Option<&Value>| {
        let mut responses = Map::new();
        responses.insert(code.into(), good);
        for &e in errors {
            responses.insert(e.into(), response(match e {
                "400" => "A field is missing, unknown or of another type.",
                "403" => "Forbidden.",
                "404" => "There is no such thing.",
                "409" => "One with this address already exists.",
                "413" => "The JSON object is too large.",
                _ => "Expected application/json.",
            }, err.clone()));
        }
        let mut out = json!({"responses": responses, "x-plain-access": access});
        if !parameters.is_empty() {
            out["parameters"] = json!(parameters);
        }
        if let Some(body) = body {
            out["requestBody"] = json!({"required": true, "content": {"application/json": {"schema": body}}});
        }
        out
    };
    let mut get_errors = if reading == "session" { vec![] } else { vec!["403"] };
    let mut made = response("Added.", thing.clone());
    made["headers"] = json!({"Location": {"schema": {"type": "string"}}});
    let now = response("The thing as it is now.", thing.clone());
    paths.insert(address.into(), json!({
        "get": op("200", response("The things of the list.", json!({"type": "array", "items": thing})), &get_errors, reading, vec![], None),
        "post": op("201", made, &["400", "403", "409", "413", "415"], writing, vec![&token], Some(&whole))}));
    let change = ["400", "403", "404", "409", "413", "415"];
    get_errors.push("404");
    paths.insert(format!("{address}/{{{key}}}"), json!({
        "get": op("200", response("One thing.", thing), &get_errors, reading, vec![&one], None),
        "put": op("200", now.clone(), &change, writing, vec![&one, &token], Some(&whole)),
        "patch": op("200", now, &change, writing, vec![&one, &token], Some(&some)),
        "delete": op("204", json!({"description": "Removed."}), &["403", "404"], writing, vec![&one, &token], None)}));
    Ok(())
}

pub fn request_contract(kinds:&Kinds,path:&str,p_kind:&str,q_kind:&str,b_kind:&str) -> Result<String,&'static str>{
    fn name(s:&str)->bool{
        let mut b=s.bytes();
        b.next().is_some_and(|c| c.is_ascii_alphabetic()||c==b'_')&&
            b.all(|c|c.is_ascii_alphanumeric()||c==b'_')
    }
    let invalid_path="A checked API path uses /api/ and literal parts or whole {field} parts.";
    let mut placeholders=HashSet::new();
    let mut repeated=false;
    for part in path.strip_prefix("/api/").ok_or(invalid_path)?.split('/') {
        if let Some(field)=part.strip_prefix('{').and_then(|s|s.strip_suffix('}')).filter(|s|name(s)){
            repeated|=!placeholders.insert(field);
        }else if part.is_empty()||!part.bytes().all(|c|c.is_ascii_alphanumeric()||matches!(c,b'-'|b'_')){
            return Err(invalid_path);
        }
    }
    let mut values=Vec::new();
    let mut wire=HashSet::new();
    let mut at_path=HashSet::new();
    for (location,k) in [("path",p_kind),("query",q_kind),("body",b_kind)]{
        if k.is_empty()&&location!="body"{continue;}
        let kind=kinds.by_name.get(k).filter(|k|k.parent.is_empty()&&k.members.is_empty()&&!k.fields.is_empty())
            .ok_or("A checked request needs a plain, nonempty kind for each declared part.")?;
        for key in &kind.fields{
            let field=kind.field_display[key].replace(' ',"_");
            let specs=kind.field_specs.borrow();
            let invalid="Checked fields need identifier names and an explicit number, text or yes/no type.";
            if !name(&field){return Err(invalid);}
            let typ=match specs.get(key){Some(Spec::Int)=>"integer",Some(Spec::Text)=>"string",Some(Spec::Bool)=>"boolean",_=>return Err(invalid)};
            if location!="body"&&!wire.insert(field.clone()){return Err("Checked path and query fields must have distinct names.");}
            if location=="path"{at_path.insert(field.clone());}
            values.push((location,field,typ));
        }
    }
    if repeated||!at_path.iter().map(String::as_str).collect::<HashSet<_>>().eq(&placeholders){
        return Err("The checked path kind must name each path placeholder exactly once.");
    }
    if values.len()>128{return Err("A checked request can have at most 128 fields.");}
    Ok(serde_json::to_string(&values).expect("static request contract"))
}

fn typed_operation(access:&str,encoded:&str)->Value{
    let mut parameters=vec![json!({"name":"X-Plain-CSRF","in":"header","required":true,"schema":{"type":"string"}})];
    let mut properties=Map::new();
    for (loc,field,kind) in serde_json::from_str::<Vec<(String,String,String)>>(encoded).expect("static request contract"){
        let mut schema=json!({"type":kind});
        if kind=="integer"{
            schema["format"]=json!("int64");
            schema["minimum"]=json!(-999999999999999999_i64);
            schema["maximum"]=json!(999999999999999999_i64);
            schema["x-plain-integer-token"]=json!(true);
        }
        if loc=="body"{properties.insert(field,schema);}
        else{parameters.push(json!({"name":field,"in":loc,"required":true,"schema":schema}));}
    }
    let required:Vec<_>=properties.keys().collect();
    let err=json!({"type":"object","properties":{"error":{"type":"string"},
        "in":{"type":"string","enum":["path","query","body"]},"field":{"type":"string"}},"required":["error"]});
    let problem=|description:&str|response(description,err.clone());
    json!({"responses":{"default":{"description":"The authored handler's response."},
        "400":problem("Invalid request input."),"403":problem("Forbidden."),
        "413":problem("The JSON object is too large."),"415":problem("Expected application/json.")},
        "x-plain-access":access,"parameters":parameters,
        "requestBody":{"required":true,"content":{"application/json":{"schema":
            {"type":"object","properties":properties,"required":required,"additionalProperties":false}}}}})
}

pub fn api_schemas(prog: &[S], types: &Types) -> Res<(String, std::collections::BTreeMap<String, String>)> {
    let mut versions = std::collections::BTreeMap::new();
    for st in walk(prog) {
        for expr in stmt_exprs(&st) {
            let mut all = Vec::new();
            walk_expr(&expr, &mut all);
            for e in all {
                if let Ex::Builtin(name, args) = &e.k {
                    if name == "api_schema" {
                        if let Some(arg) = args.first() {
                            let Ex::Text(version) = &arg.k else { unreachable!() };
                            if !versions.contains_key(version) {
                                versions.insert(version.clone(), openapi(prog, types, Some(version))?);
                            }
                        }
                    }
                }
            }
        }
    }
    Ok((openapi(prog, types, None)?, versions))
}

fn openapi(prog: &[S], types: &Types, version: Option<&str>) -> Res<String> {
    let prefix = format!("/api/{}", version.unwrap_or(""));
    let child = format!("{prefix}/");
    let included = |path: &str| version.is_none() || path == prefix || path.starts_with(&child);
    let mut components = Map::new();
    let mut paths = Map::new();
    let mut checked = Map::new();
    for st in walk(prog) {
        for expr in stmt_exprs(&st) {
            let mut all = Vec::new();
            walk_expr(&expr, &mut all);
            for e in all {
                let Ex::Builtin(name, args) = &e.k else { continue };
                if name == "api_records" {
                    let said = [1, 2, 3, 4].map(|i| match &args[i].k { Ex::Text(t) => t.as_str(), _ => unreachable!() });
                    if included(said[0]) { records(&mut paths, &mut components, types, &types.of(&args[0]), said, &st)?; }
                    continue;
                }
                if name=="api_typed" {
                    let (Ex::Text(encoded),Ex::Text(path),Ex::Text(access))=(&args[0].k,&args[1].k,&args[2].k) else {unreachable!()};
                    checked.insert(path.clone(),typed_operation(access,encoded));
                    continue;
                }
                if name != "api_data" {
                    continue;
                }
                let Ex::Text(path) = &args[1].k else { unreachable!() };
                if !included(path) { continue; }
                let value_type = types.of(&args[0]);
                let mut t = &value_type;
                while t.name() == "Maybe" {
                    t = t.arg(0);
                }
                if matches!(t.name(), "Function" | "Job" | "Nothing") {
                    return Err(EngError::new("An app API answers with data, like text, a list or a thing.", st.line, &st.file));
                }
                let kind = t.name().starts_with("Kind:");
                let mut success = schema(t, types, &mut components);
                if kind {
                    success = success["anyOf"][0].take();
                }
                let mut responses = Map::new();
                responses.insert("200".into(), response("The app's data.", success));
                if kind || value_type.name() == "Maybe" {
                    responses.insert("404".into(), response("The value is missing.", json!({"type": "object",
                        "properties": {"error": {"type": "string"}}, "required": ["error"]})));
                }
                paths.insert(path.clone(), json!({"get": {"responses": responses}}));
            }
        }
    }
    for (path,op) in checked { paths.entry(path).or_insert_with(||json!({}))["post"]=op; }
    if version.is_some() { paths.retain(|path, _| included(path)); }
    Ok(json!({"openapi": "3.1.0", "info": {"title": "Plain app API", "version": version.unwrap_or("1")},
              "paths": paths, "components": {"schemas": components}}).to_string())
}
