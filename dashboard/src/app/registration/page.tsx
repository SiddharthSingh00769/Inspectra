"use client";

import { useState } from "react";
import { ReferenceUpload } from "@/components/registration/ReferenceUpload";

import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

export default function RegistrationPage() {
  const [boardName, setBoardName] = useState("");
  const [boardId, setBoardId] = useState("");
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");

  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();

    alert(
      "Registration form is ready. Backend registration will be connected later."
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">PCB Registration</h1>
        <p className="text-sm text-muted-foreground">
          Register a PCB and upload its golden reference image.
        </p>
      </div>

      <Card className="max-w-3xl">
        <CardHeader>
          <CardTitle>New PCB</CardTitle>
        </CardHeader>

        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-5">
            <div className="space-y-2">
              <Label>PCB Name</Label>
              <Input
                required
                value={boardName}
                onChange={(e) => setBoardName(e.target.value)}
                placeholder="Enter PCB name"
              />
            </div>

            <div className="space-y-2">
              <Label>PCB ID</Label>
              <Input
                required
                value={boardId}
                onChange={(e) => setBoardId(e.target.value)}
                placeholder="PCB-001"
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>Width (mm)</Label>
                <Input
                  required
                  type="number"
                  min="0.1"
                  step="0.1"
                  value={width}
                  onChange={(e) => setWidth(e.target.value)}
                />
              </div>

              <div className="space-y-2">
                <Label>Height (mm)</Label>
                <Input
                  required
                  type="number"
                  min="0.1"
                  step="0.1"
                  value={height}
                  onChange={(e) => setHeight(e.target.value)}
                />
              </div>
            </div>

            <ReferenceUpload />

            <Button type="submit" className="w-full">
              Register PCB
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}